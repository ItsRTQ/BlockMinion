"""Local, revision-bound gear comparisons. Only exact, recognised registrations are editable."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from . import build, chat, fabric, gear
from .composition import addressable_cards
from .conversation import ConversationTransaction, turn_state
from .creative import _words
from .design_assets import _replace
from .execution import execution, safe_path
from .made import _blank_comments
from .modmap import mod_map
from .state import StateError
from .validation import InputError

_MANIFEST = ".mod-orchestra/generation-manifest.json"
_NUMBER = r"(?:0|[1-9][0-9]{0,6})"
_VERBS = {
    "increase": 1, "raise": 1, "boost": 1, "buff": 1, "aumenta": 1, "sube": 1,
    "decrease": -1, "reduce": -1, "lower": -1, "nerf": -1, "baja": -1,
    "set": 0, "change": 0, "pon": 0, "cambia": 0, "fija": 0,
}
_ALIASES = {"espada": "sword", "hacha": "axe", "pico": "pickaxe", "pala": "shovel", "azada": "hoe",
            "escudo": "shield", "arma": "weapon", "herramienta": "tool"}


def _request(text):
    """Match an entire numeric request. A mixed request stays with the coordinator."""
    if not isinstance(text, str) or len(text) > 500:
        return None
    words = " ".join(text.casefold().replace("ñ", "n").strip(".! ").split())
    words = re.sub(r",? (?:but )?(?:keep|leave) (?:their |the )?abilities unchanged$", "", words)
    words = re.sub(r",? sin cambiar (?:las |sus )?habilidades$", "", words)
    tail = re.search(r"(?<=[0-9%]),? (?:except|excepto|menos) (.+)$", words)
    if tail:
        words = words[:tail.start()]
    m = re.fullmatch(r"(?:please |por favor )?(\w+) (.+?) (by |to |a |en |un )?("
                     + _NUMBER + r"(?:[.,]\d{1,2})?)\s*(%)?", words)
    if not m or m[1] not in _VERBS:
        return None
    direction = 0 if m[3] in ("to ", "a ") else _VERBS[m[1]]
    if not direction and (m[5] or m[3] in ("by ", "en ", "un ")):
        return None
    stats = r"(durability|durabilidad|attack damage|damage|dano de ataque|dano)"
    match = re.fullmatch(r"(?:the |la |el )?" + stats + r" (?:of |on |for |de |del )?(.+)", m[2])
    if match:
        stat, target = match.groups()
    elif match := re.fullmatch(r"(.+?)(?:'s?)? " + stats, m[2]):
        target, stat = match.groups()
    else:
        return None
    if stat in ("durability", "durabilidad"):
        stat = "durability"
    else:
        stat = "damage"
    if tail:
        target += " except " + tail[1]
    return stat, target, direction, Decimal(m[4].replace(",", ".")), bool(m[5])


def _select(words, pieces):
    """Use exact names first, then supported categories. Never silently drop a target."""
    selected = set()
    ambiguous = False
    for part in re.split(r"\s*(?:,|\band\b|\by\b)\s*", words):
        both = bool(re.match(r"^(?:both|amb[oa]s)\b", part))
        many = both or bool(re.match(r"^(?:all|tod[oa]s)\b", part))
        part = re.sub(r"^(?:all |both |tod[oa]s |amb[oa]s )?(?:of )?(?:the |my |mi |mis |el |la |los |las )?", "", part)
        if part.startswith("@"):
            key = part[1:]
            if key not in pieces:
                return None
            selected.add(key)
            continue
        name = _words(part)
        if not name:
            return None
        exact = {key for key, piece in pieces.items() if name in (_words(key), _words(piece.label))}
        if exact and not many:
            options = exact
        else:
            single = name.removesuffix("s")
            many |= single != name
            token = _ALIASES.get(single, single)
            options = {key for key, piece in pieces.items() if token in piece.categories
                       or _words(key).endswith(" " + token) or _words(key) == token}
        if not options:
            return None
        ambiguous |= len(options) > 1 and not many or both and len(options) != 2
        selected.update(options)
    return selected, ambiguous


def _targets(target, pieces):
    included, *excluded = re.split(r" (?:except|excepto|menos) ", target, maxsplit=1)
    result = _select(included, pieces)
    if not result:
        return None
    ids, ambiguous = result
    if excluded:
        removed = _select(excluded[0], pieces)
        if not removed or removed[1] or not removed[0] <= ids:
            return None
        ids -= removed[0]
    return sorted(ids), ambiguous


@dataclass
class _Piece:
    label: str
    categories: set
    tier: str = ""
    durability: int | None = None
    durability_span: tuple | None = None
    damage_span: tuple | None = None
    bonus: Decimal | None = None
    damage: Decimal | None = None
    sword: bool = False
    custom: bool = False


def _read(root, files, relative):
    if relative not in files:
        return ""
    path = safe_path(root, relative)
    if path.stat().st_size > 1024 * 1024:
        raise StateError("This file is too large for a local gear edit.")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != files[relative]:
        raise StateError("Gear changed. Review these items again.")
    return data.decode("utf8")


def _tier_methods(name, uses, newline):
    # TieredItem applies getUses() after Item.Properties. Preserve the existing
    # no-arg constructor and INSTANCE, overriding only a selected item's tier.
    return newline.join([
        "private final int uses;",
        f"    public {name}() {{ this({uses}); }}",
        f"    public {name}(int uses) {{ this.uses = uses; }}",
        "    @Override public int getUses() { return uses; }",
    ])


def _tool(piece, key, parent, statement, read, tier_changes):
    name = gear.cls(parent) + "Tier"
    kind = key.removeprefix(parent + "_")
    if kind not in gear.TOOL_ATTRS:
        return
    klass = gear.TOOL_ATTRS[kind][0]
    pattern = (rf"new {klass}\((?P<tier>{name}\.INSTANCE|new {name}\((?P<uses>{_NUMBER})\)), "
               rf"new Item\.Properties\(\)\.attributes\({klass}\.createAttributes\({name}\.INSTANCE, "
               rf"(?P<damage>-?{_NUMBER}(?:\.\d+)?F?), -?[0-9]+(?:\.[0-9]+)?F\)\)\)\);")
    match = re.compile(pattern).match(statement.string, statement.end())
    if not match:
        return
    path = f"gear/{name}.java"
    source = read(path)
    body = _blank_comments(source)
    default = re.search(r"@Override public int getUses\(\) \{ return (" + _NUMBER + r"); \}", body)
    bonus = re.search(r"@Override public float getAttackDamageBonus\(\) \{ return (-?\d{1,6}(?:\.\d{1,6})?)F; \}", body)
    declaration = (f"public final class {name} implements Tier {{"
                   f" public static final {name} INSTANCE = new {name}();")
    if not bonus or " ".join(body.split()).count(declaration) != 1:
        return
    newline = "\r\n" if "\r\n" in source else "\n"
    if default and not match["uses"]:
        # Only augment the generated tier. Existing fields, constructors or
        # initializers can collide with (or override) the per-item constructor.
        if (not " ".join(body[:default.start()].split()).endswith(declaration)
                or re.search(rf"\b(?:uses\b|{name}\s*\()", body[default.end():])):
            return
        uses = int(default[1])
        tier_changes[path] = source[:default.start()] + _tier_methods(name, uses, newline) + source[default.end():]
    else:
        ctor = re.search(rf"public {name}\(\) \{{ this\(({_NUMBER})\); \}}", body)
        if not ctor or _tier_methods(name, ctor[1], newline) not in body:
            return
        uses = int(match["uses"] or ctor[1])
    piece.tier = name
    piece.durability, piece.durability_span = uses, match.span("tier")
    piece.sword = kind == "sword"
    piece.bonus = Decimal(bonus[1]) + 1  # unenchanted player base + tier
    piece.damage = piece.bonus + Decimal(match["damage"].removesuffix("F"))
    piece.damage_span = match.span("damage")


def _shield(piece, statement, read):
    pattern = (r"new (?P<cls>[a-zA-Z]\w*ShieldItem|ShieldItem)\(new Item\.Properties\(\)\.durability\("
               rf"(?P<value>{_NUMBER}|(?P=cls)\.MAX_DURABILITY)\)\)\);")
    match = re.compile(pattern).match(statement.string, statement.end())
    if not match:
        return
    value, name = match["value"], match["cls"]
    piece.custom = name != "ShieldItem"
    if piece.custom:
        body = _blank_comments(read(f"gear/{name}.java"))
        if (not re.search(rf"\bclass {name} extends (?:Item|ShieldItem)\b", body)
                or not re.search(rf"\b{name}\(Item\.Properties properties\)\s*\{{\s*super\(properties\);", body)):
            return
        if not value.isdecimal():
            const = re.findall(rf"\bpublic static final int MAX_DURABILITY = ({_NUMBER});", body)
            if len(const) != 1 or len(re.findall(r"\bMAX_DURABILITY\b", body)) != 1:
                return
            value = const[0]
    if value.isdecimal():
        piece.durability, piece.durability_span = int(value), match.span("value")


def _inventory(store, pid, source):
    graph = mod_map(store, pid)
    nodes, cards = graph["components"]["nodes"], addressable_cards(graph)
    root = Path(source["root"])
    raw = safe_path(root, _MANIFEST).read_bytes()
    files = fabric.current_hashes(json.loads(raw))
    folder = "src/main/java/" + store.project(pid)["spec"]["package"].replace(".", "/") + "/"
    originals, tier_changes, pieces = {}, {}, {}

    def read(path):
        if path not in originals:
            originals[path] = _read(root, files, folder + path)
        return originals[path]

    main = _blank_comments(read("ModMain.java"))
    pattern = re.compile(r'(?m)^    public static final Item ([A-Z0-9_]+) = Registry\.register\(BuiltInRegistries\.ITEM, '
                         r'id\("([a-z0-9_]+)"\),\s+')
    statements = {m[2]: m for m in pattern.finditer(main) if m[1] == m[2].upper()}
    families = set(gear.TOOL_ATTRS) | {"shield", "weapon", "tool"}
    for key, node in nodes.items():
        tool = node["kind"] == "tool" and node.get("parent")
        categories = families.intersection(node["categories"])
        suffix = key.rsplit("_", 1)[-1]
        if suffix in families:
            categories.add(suffix)
        if not categories:
            continue
        if categories.intersection(gear.TOOL_ATTRS):
            categories.add("tool")
        if categories.intersection({"sword", "axe"}):
            categories.add("weapon")
        piece = pieces[key] = _Piece(cards[key]["title"], categories)
        if key not in statements:
            continue
        if tool:
            _tool(piece, key, node["parent"], statements[key], read, tier_changes)
        elif "shield" in categories:
            _shield(piece, statements[key], read)
    # Do not detach a durability constant that also drives a separate cap.
    # A simple constant used only by its registration is safe to replace there.
    for item in pieces.values():
        if item.custom and item.durability_span:
            start, end = item.durability_span
            value = main[start:end]
            if value.isdecimal():
                continue
            owner = value.split(".")[0]
            external = re.compile(rf"\b{owner}\s*\.\s*(?:MAX_DURABILITY\b|\*)")
            if (external.search(main[:start] + main[end:]) or any(
                    external.search(_blank_comments(_read(root, files, path)))
                    for path in files if path.endswith(".java") and path != folder + "ModMain.java")):
                item.durability = item.durability_span = None
    return pieces, folder, originals, tier_changes, raw


def _new_value(piece, request):
    stat, _, direction, amount, percent = request
    before = getattr(piece, stat)
    if before is None:
        return None, False
    target = amount if not direction else before + direction * (before * amount / 100 if percent else amount)
    value = target
    # Vanilla swords use an integral modifier. Round the modifier, not the tier's bonus.
    if stat == "durability":
        value = value.to_integral_value(rounding=ROUND_HALF_UP)
    elif piece.sword:
        value = (value - piece.bonus).to_integral_value(rounding=ROUND_HALF_UP) + piece.bonus
    else:
        value = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not (1 <= value <= (1000000 if stat == "durability" else 2048)) or value == before:
        return None, False
    return value, value != target


def _review(store, pid, text, held=False):
    request = _request(text)
    if not request:
        return {"matched": False}, None
    plan = chat.current_plan(store, pid)
    if (chat._pending_turn(store, pid) or store.get_setting(pid, chat.REVIEW_KEY)
            or plan and (not plan.get("launched") or (chat.progress(store, pid, plan) or {}).get("state") != "done")):
        return {"matched": False}, None
    source = build._source(store, pid, held=held)
    pieces, folder, originals, tiers, manifest = _inventory(store, pid, source)
    targets = _targets(request[1], pieces)
    if not targets or not targets[0]:
        return {"matched": False}, None
    ids, ambiguous = targets
    stat = request[0]
    rows, values = [], {}
    for key in ids:
        piece = pieces[key]
        before = getattr(piece, stat)
        after, rounded = _new_value(piece, request)
        siblings = [k for k, other in pieces.items() if k != key and piece.tier and piece.tier == other.tier]
        rows.append({"id": key, "label": piece.label, "before": float(before) if before is not None else None,
                     "after": float(after) if after is not None else None, "rounded": rounded,
                     "shared": siblings, "custom": piece.custom})
        if after is not None:
            values[key] = after
    draft = store.get_setting(pid, "update_draft")
    revision = store.digest("gear-preview", {"source": source, "rows": rows, "text": text, "draft": draft,
                                             "conversation": turn_state(store, pid)["pending_revision"]})
    return {"matched": True, "draft": bool(draft), "revision": revision, "stat": stat, "rows": rows,
            "pending": bool(source["pending"]), "ambiguous": ambiguous}, (source, pieces, folder, originals, tiers, manifest, values)


def preview(store, pid, text):
    return _review(store, pid, text)[0]


def _replacements(selected, stat, info):
    source, pieces, folder, originals, tiers, manifest, values = info
    changes, edits = {}, []
    for key in selected:
        if key not in values:
            raise StateError("Review the selected gear again.")
        piece, value = pieces[key], values[key]
        if stat == "damage":
            modifier = value - piece.bonus
            literal = str(int(modifier)) if piece.sword else format(modifier, "f") + "F"
            edits.append((*piece.damage_span, literal))
        else:
            literal = str(int(value))
            if piece.tier:
                literal = f"new {piece.tier}({literal})"
                path = f"gear/{piece.tier}.java"
                if path in tiers:
                    changes[path] = tiers[path]
            edits.append((*piece.durability_span, literal))
    main = originals["ModMain.java"]
    for start, end, replacement in sorted(edits, reverse=True):
        main = main[:start] + replacement + main[end:]
    changes["ModMain.java"] = main
    updates = {folder + path: (originals[path].encode(), content.encode()) for path, content in changes.items()}
    hashes = {name: hashlib.sha256(content).hexdigest() for name, (_, content) in updates.items()}
    revised = fabric.revised_manifest(json.loads(manifest), run_id="gear-edit", actor="user", files=hashes)
    updates[_MANIFEST] = (manifest, revised.encode())
    return updates


def apply(store, pid, *, text, revision, ids, confirmed):
    from .dispatch import _reopen_build, _source_changed

    if (confirmed is not True or not isinstance(ids, list) or not ids or
            any(not isinstance(key, str) for key in ids) or len(set(ids)) != len(ids)):
        raise InputError("Choose the gear to edit and confirm the comparison first.")
    with execution(store, pid, "gear_edit"):
        written = {}
        try:
            with store.tx() as con:
                local = ConversationTransaction(store, con)
                view, info = _review(local, pid, text, held=True)
                if (not view.get("draft") or view["pending"] or revision != view["revision"]):
                    raise StateError("Review the current update draft before changing gear.")
                source, pieces, _, _, _, _, values = info
                root = Path(source["root"])
                for path, (original, changed) in _replacements(ids, view["stat"], info).items():
                    if safe_path(root, path).read_bytes() != original:
                        raise StateError("The project changed during the edit. Review it again.")
                    _replace(root, path, changed)
                    written[path] = (original, changed)
                # Verify all effective stats against the resulting approved files.
                updated = _inventory(local, pid, build._source(local, pid, held=True))[0]
                for key, item in pieces.items():
                    for stat in ("durability", "damage"):
                        expected = values[key] if key in ids and view["stat"] == stat else getattr(item, stat)
                        if getattr(updated.get(key), stat, None) != expected:
                            raise StateError("Could not verify gear changes. No changes were kept.")
                _source_changed(local, pid)
                _reopen_build(local, pid)
                changes = [row for row in view["rows"] if row["id"] in ids]
                local.add_event(pid, "user", "GEAR_EDITED", {"stat": view["stat"], "changes": changes})
                lines = [f"{row['label']} {row['before']:g} → {row['after']:g}" for row in changes]
                local.chat_add(pid, "system", view["stat"].capitalize() + " · " + ", ".join(lines),
                               meta={"gear_edit": True})
        except Exception:
            for path, (old, new) in reversed(written.items()):
                if safe_path(root, path).read_bytes() == new:
                    _replace(root, path, old)
            raise
    return {"stat": view["stat"], "changes": changes}
