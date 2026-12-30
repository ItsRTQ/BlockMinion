"""Versioned, project-local component relationships for planning and scoped changes.

The visual map can fold a whole set into one card. Here a registered piece keeps
its own ID. A family is a discovery hint, never permission to edit its members.
"""
from __future__ import annotations

import heapq
import re

from .gear import TOOL_ATTRS, gear_recipes
from .spec import ARMOR_KINDS, behavior_id, read_spec
from .state import Store
from .variants import variant_ids, variant_recipes

SCHEMA = 1
REPORT = [
    "Model the approved behavior as reusable rules with explicit triggers, effects, exit conditions and state ownership.",
    "Reuse existing components. Keep registry IDs stable and version any persistent data. Test unaffected siblings.",
    "For the features or pieces you actually implemented, optionally report a top-level components object keyed by their exact local IDs.",
    'Each value may contain "categories" (short snake_case labels), "uses" (existing local IDs), "trigger", "effect", "exit" '
    '(short factual descriptions) and "state_version" (positive integer for saved data). Do not invent absent state or extra content.',
]


def piece_parents(spec):
    parts = {p: m.identifier for m in spec.materials for p in m.item_ids()}
    parts.update((p, block.identifier) for block, _, p in variant_ids(spec))
    return parts


def record_components(store, pid, task_id, handoff, run_id, targets):
    """Only record bounded facts from successful work on the requested cards and their outputs."""
    raw = handoff.get("components")
    if not isinstance(raw, dict) or not raw or len(raw) > 128:
        return
    from .modmap import mod_map
    graph = mod_map(store, pid)["components"]
    nodes = graph["nodes"]
    allowed = set(targets)
    allowed.update(cid for cid, node in nodes.items() if node.get("producer") in targets)
    accepted = {}
    for cid, fields in raw.items():
        if cid not in allowed or cid not in nodes or not isinstance(fields, dict):
            continue
        data = {}
        for key in ("categories", "uses"):
            values = fields.get(key)
            if isinstance(values, list) and len(values) <= 32 and all(
                    isinstance(v, str) and re.fullmatch(r"[a-z0-9][a-z0-9_]{0,79}", v) for v in values):
                if key == "uses" and any(v == cid or v not in nodes for v in values):
                    continue
                data[key] = sorted(set(values))
        for key in ("trigger", "effect", "exit"):
            value = fields.get(key)
            if isinstance(value, str) and 0 < len(value.strip()) <= 200:
                data[key] = " ".join(value.split())
        version = fields.get("state_version")
        if type(version) is int and 1 <= version <= 2**31 - 1:
            data["state_version"] = version
        if data:
            accepted[cid] = data
    if accepted:
        store.add_event(pid, "controller", "COMPONENTS_REPORTED",
                        {"schema": SCHEMA, "task": task_id, "run": run_id, "components": accepted})


def current_reports(store, pid, active):
    """Replay per-field updates for live nodes only. A reused ID starts with no inherited facts."""
    reports = {}
    for event in heapq.merge(store.events_of(pid, "COMPONENTS_REPORTED"), store.events_of(pid, "FEATURE_REMOVED"),
                             key=lambda row: row["id"]):
        if event["actor"] != "controller":
            continue
        report = event["payload"]
        if event["kind"] == "FEATURE_REMOVED":
            retired = {report["card"]["id"], report["recipe"]}
            for cid in retired:
                reports.pop(cid, None)
            for facts in reports.values():
                if "uses" in facts:
                    facts["uses"] = [dep for dep in facts["uses"] if dep not in retired]
        elif report.get("schema") == SCHEMA:
            for cid, data in report["components"].items():
                if cid in active:
                    reports.setdefault(cid, {}).update(data)
    return reports


def component_index(store, pid, project, cards, edges):
    """Recompute from current declarations. Save only worker-reported additions in the Footprint."""
    spec = read_spec(project["spec"])
    nodes = {cid: {"kind": c["kind"], "categories": [c["kind"]], "files": list(c.get("files") or [])}
             for cid, c in cards.items() if c["kind"] != "vanilla"}
    for cid, card in cards.items():
        if card.get("made", {}).get("feature"):
            nodes[cid]["producer"] = card["made"]["feature"]
    java = "src/main/java/" + spec.package.replace(".", "/")
    links = []
    seen = set()

    def link(src, dst, kind, label=None):
        key = (src, dst, kind, label)
        if key not in seen and src != dst:
            seen.add(key)
            edge = {"from": src, "to": dst, "kind": kind}
            if label:
                edge["label"] = label
            links.append(edge)

    def piece(parent, ident, kind, category, shared, baseline=None):
        # A historical custom card with a conflicting ID must not be silently retargeted.
        if ident in nodes:
            return
        files = [f"{java}/ModMain.java", f"src/main/resources/assets/{pid}/models/item/{ident}.json"]
        if kind == "tool":
            files.append(cards[parent]["files"][0])
        nodes[ident] = {"parent": parent, "kind": kind, "categories": [kind, category],
                        "files": files, "shared": shared}
        if baseline:
            nodes[ident]["generator_defaults"] = baseline
        link(parent, ident, "piece")

    for mat in spec.materials:
        for key in mat.tools:
            _, damage, speed = TOOL_ATTRS[key]
            piece(mat.identifier, f"{mat.identifier}_{key}", "tool", key, "tool tier",
                  {"shared": {"durability": mat.durability, "damage_bonus": mat.attack_damage_bonus},
                   "individual": {"damage_modifier": damage, "speed_modifier": speed}})
        for key in mat.armor:
            piece(mat.identifier, f"{mat.identifier}_{key}", "armor", key, "armor material",
                  {"shared": {"toughness": mat.toughness, "durability_multiplier": mat.armor_durability},
                   "individual": {"defense": mat.armor_defense[ARMOR_KINDS.index(key)]}})
    for block, kind, ident in variant_ids(spec):
        piece(block.identifier, ident, "block", kind, "base block")
    for ore in spec.ores:
        if ore.block in nodes:
            node = nodes[ore.block]
            node["categories"].append("ore")
            node["files"].extend(f"src/main/resources/data/{pid}/worldgen/{kind}/{ore.block}.json"
                                 for kind in ("configured_feature", "placed_feature"))
            for biome in ore.biomes:
                link("biome:" + biome, ore.block, "generation_target")
    for edge in edges:
        link(edge["from"], edge["to"], edge["kind"], edge.get("label"))
    for b in spec.behaviors:
        cid = behavior_id(b.title)
        if cid not in nodes:
            continue
        nodes[cid]["categories"].append(b.kind)
        nodes[cid]["criteria"] = list(b.acceptance)
        for other in b.after:
            link(behavior_id(other), cid, "requires")
    for recipe in gear_recipes(spec) + variant_recipes(spec):
        for ingredient in dict.fromkeys(recipe.key.values() if recipe.kind == "shaped" else recipe.ingredients):
            source = ingredient.removeprefix(pid + ":")
            if ":" in source or source.startswith("#"):
                source = "vanilla:" + source
            link(source, recipe.result, "crafts", recipe.id)
    for cid, facts in current_reports(store, pid, nodes).items():
        nodes[cid]["reported"] = facts

    groups, candidates = {}, {}
    for cid, node in sorted(nodes.items()):
        facts = node.get("reported", {})
        for dep in facts.get("uses", []):
            if dep in nodes:
                link(dep, cid, "uses")
        # Lexical candidates can surface future categories in any theme, even for one item.
        # Keep them separate from confirmed categories so they cannot imply membership.
        if node["kind"] not in ("tab", "material", "custom") and not node.get("parent"):
            candidates.setdefault(cid.rsplit("_", 1)[-1], []).append(cid)
        node["categories"] = sorted(set(node["categories"] + facts.get("categories", [])))
        for name in node["categories"]:
            groups.setdefault(name, []).append(cid)
    index = {"schema": SCHEMA, "project": pid, "nodes": nodes, "groups": groups, "links": links,
             "family_hints": {k: ids for k, ids in candidates.items() if len(ids) > 1}}
    index["revision"] = Store.digest("components", index)
    return index


def addressable_cards(graph):
    """Flatten pieces for chat without duplicating cards on the visual map."""
    cards = {c["id"]: c for c in graph["cards"]}
    for cid, part in graph["components"]["nodes"].items():
        if "parent" in part:
            cards[cid] = {"id": cid, "title": cid.replace("_", " ").title(), "kind": part["kind"],
                          "files": part["files"], "owner": "spec", "parent": part["parent"],
                          "description": f"Individual piece of {part['parent']}. Shared {part['shared']}. "
                                         "Change only the selected piece. Preserve sibling defaults."}
    return cards


def context(index, focus=None, limit=1800):
    """A bounded summary for coordinators and workers. Never infer authorization from categories."""
    lines = ["## Components (local IDs, data only). Reuse shared logic. Verify current source before editing."]
    if focus is None:
        for name, ids in index["family_hints"].items():
            lines.append(f"- Possible family {name} (verify before grouping): " + ", ".join(ids))
    for cid, node in sorted(index["nodes"].items()):
        if focus is not None and cid not in focus:
            continue
        info = []
        if "parent" in node:
            info.append(f"piece of {node['parent']} ({node['shared']})")
        if focus is not None and node.get("generator_defaults"):
            info.append("original generator defaults, verify in source " + str(node["generator_defaults"]))
        if node.get("reported"):
            info.append("reported " + str(node["reported"]))
        if info:
            lines.append(f"- {cid}: " + ", ".join(info))
    for edge in index["links"]:
        if edge["kind"] in ("requires", "uses", "makes", "generation_target") and (
                focus is None or edge["from"] in focus or edge["to"] in focus):
            lines.append(f"- {edge['to']} depends on {edge['from']} ({edge['kind']})")
    return "\n".join(lines)[:limit] if len(lines) > 1 else ""
