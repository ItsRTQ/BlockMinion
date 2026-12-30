"""Local, read-only proof for a single recipe removal. Never take paths from the chat plan."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import fabric, made, modmap, update_drafts
from .code_bridge import _parse
from .composition import current_reports, piece_parents
from .execution import files_under, safe_path
from .spec import INGREDIENT_RE, behavior_id, read_spec
from .state import StateError, Store
from .validation import project_id

_MANIFEST = ".mod-orchestra/generation-manifest.json"
_DEVICE = re.compile(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$)")


class _Blocked(Exception):
    pass


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _targets(pid, files):
    data = f"src/main/resources/data/{pid}/"
    recipe = None
    for path in files:
        if (not path.startswith(data) or len(path) > 240 or any(_DEVICE.match(p) for p in path.split("/"))):
            raise _Blocked("unsupported")
        local = path[len(data):]
        if match := re.fullmatch(r"recipe/([a-z0-9_-]+)\.json", local):
            if recipe:
                raise _Blocked("unsupported")
            recipe = match[1]
        elif not re.fullmatch(r"advancement/recipes/(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.json", local):
            raise _Blocked("unsupported")
    if not recipe or len(files) > 2:
        raise _Blocked("unsupported")
    return recipe


def _ownership(store, pid, card, manifest):
    """Bind every target to the original completed feature run, never just the latest card claim."""
    target = set(card["files"])
    history = {path: manifest["files"].get(path) for path in target}
    previous = revision = None
    for rev in manifest.get("revisions", []):
        for path in rev.get("removed", []):
            if path in target:
                history[path] = None
        if target.intersection(rev["files"]):
            previous, revision = history.copy(), rev
            history.update({k: v for k, v in rev["files"].items() if k in target})
    if (not revision or revision["actor"] != "agent:coder" or set(revision["files"]) != target
            or revision.get("removed") or not all(history.values())):
        raise _Blocked("ownership")
    tid = f"{pid}:FEATURE:{card['id']}"
    with store.tx() as con:
        run = con.execute("""SELECT handoff_json FROM runs WHERE project_id=? AND id=? AND task_id=?
                             AND role='coder' AND state='DONE'""", (pid, revision["run"], tid)).fetchone()
    if not run or not any(h["by"] == "run:" + revision["run"] for h in card["history"]):
        raise _Blocked("ownership")
    handoff = json.loads(run["handoff_json"] or "{}")
    if set(handoff.get("accepted_changes", {}).get("accepted", [])) != target:
        raise _Blocked("ownership")
    return previous


def _dependencies(store, pid, project, cards, card, recipe):
    """Check both directions of declared relationships without triggering made.load's lazy writes."""
    cid = card["id"]
    ids = {recipe, cid}
    paths = {p.casefold() for p in card["files"]}
    spec = read_spec(project["spec"])
    derived, _ = modmap.derived_cards(project["spec"], None, fold=False)
    if (ids.intersection(derived.keys() | spec.local_ids()) or any(r.id == recipe for r in spec.recipes)
            or any(behavior_id(b.title) in ids for b in spec.behaviors)
            or set(card["produces"]) - {recipe} or recipe in cards and recipe != cid):
        raise _Blocked("ownership")
    for other in cards.values():
        if other["id"] == cid:
            continue
        if ids.intersection(other["derived_from"]):
            raise _Blocked("dependency")
        if ids.intersection(other["produces"]) or paths.intersection(p.casefold() for p in other["files"]):
            raise _Blocked("ownership")
    entries = made.load(store, pid, persist=False)["entries"]
    for key, entry in entries.items():
        if (key in ids or entry.get("card") == cid) and (
                key != recipe or entry.get("card") != cid or entry["kind"] != "content" or entry.get("registry")
                or entry.get("path") or entry.get("files") or entry.get("for")):
            raise _Blocked("world")
        if ids.intersection(entry.get("for", ())):
            raise _Blocked("dependency")
        if (paths.intersection(p.casefold() for p in entry.get("files", []))
                or (entry.get("path") or "").casefold() in paths):
            raise _Blocked("ownership")
    active = {k for k, c in derived.items() if c["kind"] != "vanilla"}
    active.update(cards, entries, piece_parents(spec))
    for key, facts in current_reports(store, pid, active).items():
        if key in ids and facts.get("state_version"):
            raise _Blocked("world")
        if key not in ids and ids.intersection(facts.get("uses", [])):
            raise _Blocked("dependency")
    for task in store.tasks(pid):
        name = task["id"]
        if task["state"] not in ("DONE", "CANCELLED") and (
                name == f"{pid}:FEATURE:{cid}" or
                ":CHANGE:" in name and ids.intersection(name.split(":CHANGE:")[1].rsplit(":", 1)[0].split("+"))):
            raise _Blocked("busy")


def _unlock(doc, key, previous):
    rewards = doc["rewards"]
    recipes = rewards["recipes"]
    if not isinstance(recipes, list) or recipes.count(key) != 1 or not doc.get("criteria"):
        raise _Blocked("ownership")
    if not previous:
        # Do not delete an advancement that grants other rewards or has its own display.
        if (set(doc) - {"parent", "criteria", "requirements", "rewards", "sends_telemetry_event"}
                or set(rewards) != {"recipes"} or recipes != [key]):
            raise _Blocked("dependency")
        return None
    # A shared unlock is editable only when subtracting this one ID recovers
    # the exact prior *bytes* accepted before the feature existed.
    recipes.remove(key)
    if recipes and key not in json.dumps(doc):
        for indent in (None, 2, 4):
            text = json.dumps(doc, indent=indent)
            for suffix in ("", "\n", "\r\n"):
                candidate = text + suffix
                if _digest(candidate.encode()) == previous:
                    return candidate
    raise _Blocked("dependency")


def _ingredients(doc):
    kind = doc["type"].removeprefix("minecraft:")
    if kind == "crafting_shapeless":
        values = doc["ingredients"]
        if not isinstance(values, list) or not 1 <= len(values) <= 9:
            raise _Blocked("unsupported")
    elif kind == "crafting_shaped":
        rows, key = doc["pattern"], doc["key"]
        if (not isinstance(rows, list) or not 1 <= len(rows) <= 3
                or any(not isinstance(row, str) or not 1 <= len(row) <= 3 for row in rows)
                or len(set(map(len, rows))) != 1 or not isinstance(key, dict) or not key
                or set("".join(rows)) - {" "} != set(key)):
            raise _Blocked("unsupported")
        values = key.values()
    elif kind in ("smelting", "blasting", "smoking", "campfire_cooking"):
        values = [doc["ingredient"]]
    else:
        raise _Blocked("unsupported")
    kept = set()
    for group in values:
        options = group if isinstance(group, list) else [group]
        if not options:
            raise _Blocked("unsupported")
        for option in options:
            if not isinstance(option, dict) or set(option) not in ({"item"}, {"tag"}):
                raise _Blocked("unsupported")
            name = option.get("item", option.get("tag"))
            if not isinstance(name, str) or name.startswith("#") or not INGREDIENT_RE.fullmatch(name):
                raise _Blocked("unsupported")
            kept.add("#" + name if "tag" in option else name)
    return sorted(kept)


def _source(root, hashes, previous, recipe):
    """Reject unknown source, unexpected references and stale accepted content."""
    # Advancement IDs (including the recipes/ prefix) need not match their recipe.
    # A shared advancement will still exist, so references to it remain valid.
    ids = [recipe] + [p.split("/advancement/")[1][:-5] for p, old in previous.items()
                      if not old and "/advancement/" in p]
    targets_pattern = "|".join(map(re.escape, ids))
    reference = re.compile(rf"(?<![a-z0-9_:/-])(?:{root.name}:)?(?:{targets_pattern})(?![a-z0-9_/-])".encode(), re.I)
    remaining = {p for p in hashes if p.startswith("src/")}
    targets = {}
    for path in files_under(root, "src"):
        rel = path.relative_to(root).as_posix()
        if rel not in remaining or path.stat().st_size > 16 * 1024 * 1024:
            raise _Blocked("changed")
        remaining.remove(rel)
        raw = path.read_bytes()
        if _digest(raw) != hashes[rel]:
            raise _Blocked("changed")
        if rel in previous:
            targets[rel] = _parse(raw.decode("utf8"))
            continue
        if path.suffix == ".json" and b"\\" in raw:
            raw = json.dumps(_parse(raw)).encode()
        if reference.search(raw) or recipe == path.stem:
            raise _Blocked("dependency")
    if remaining or targets.keys() != previous.keys():
        raise _Blocked("changed")
    return targets


def inspect(store, pid, card_id):
    """Review only. Recompute under the project lock before committing any change."""
    result = {"card": card_id, "title": "", "recipe": "", "keep": [], "delete": [], "edits": {},
              "hashes": {}, "revision": "", "blocker": ""}
    try:
        project_id(pid)
        project = store.project(pid)
        cards = modmap.custom_cards(store, pid)
        card = cards.get(card_id)
        if not card:
            raise _Blocked("world" if card_id in read_spec(project["spec"]).local_ids() else "unsupported")
        result["title"] = card["title"]
        if card["kind"] != "custom" or card["status"] not in ("generated", "verified") or not card["files"]:
            raise _Blocked("unsupported")
        files = card["files"]
        recipe = _targets(pid, files)
        result["recipe"] = recipe
        root = Path(project["root"])
        if (not root.is_absolute() or root != update_drafts.workspace_root(store, pid)
                or project["spec"]["mod_id"] != pid or pid == "minecraft"):
            raise _Blocked("unsafe")
        safe_path(Path(root.anchor), root.relative_to(root.anchor))
        _dependencies(store, pid, project, cards, card, recipe)
        path = safe_path(root, _MANIFEST)
        if path.stat().st_size > 8 * 1024 * 1024:
            raise _Blocked("unsafe")
        raw = path.read_bytes()
        manifest = _parse(raw)
        previous = _ownership(store, pid, card, manifest)
        hashes = fabric.current_hashes(manifest)
        docs = _source(root, hashes, previous, recipe)
        edits, delete = {}, []
        for rel, doc in docs.items():
            if rel.startswith(f"src/main/resources/data/{pid}/recipe/"):
                if previous[rel]:
                    raise _Blocked("ownership")
                keep = _ingredients(doc)
                delete.append(rel)
            elif (text := _unlock(doc, f"{pid}:{recipe}", previous[rel])) is not None:
                edits[rel] = text
            else:
                delete.append(rel)
        result.update(delete=sorted(delete), edits=edits, keep=keep,
                      hashes={_MANIFEST: _digest(raw), **{p: hashes[p] for p in files}})
        result["revision"] = Store.digest("recipe-removal", {"project": pid, "root": str(root), "card": card,
                                                            "spec": project["spec"], "impact": result})
    except _Blocked as exc:
        result["blocker"] = exc.args[0]
    except (StateError, OSError, ValueError, AttributeError, TypeError, KeyError, RecursionError):
        result["blocker"] = "unsafe"
    return result
