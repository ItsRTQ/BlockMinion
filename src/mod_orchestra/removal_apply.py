"""Apply only the locally reviewed recipe delta. A provider cannot supply paths or bytes."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from pathlib import Path

from . import chat, fabric, modmap, removal
from .conversation import ConversationTransaction
from .evidence import sha256_file
from .execution import UnsafePath, execution, safe_path
from .state import StateError, Store
from .update_drafts import workspace_root
from .validation import project_id


_MANIFEST = ".mod-orchestra/generation-manifest.json"
_STALE = "The project or plan changed. Review the removal again."
_CONFLICT = "The removal cannot be restored safely. Keep the project for recovery."


def _root(store, pid):
    project = store.project(pid)
    root = Path(project["root"])
    if (root != workspace_root(store, project_id(pid)) or root.name != pid
            or project["spec"]["mod_id"] != pid or not root.is_absolute()
            or any(p.casefold() in (".minecraft", "saves") for p in root.parts)):
        raise StateError("This is not the reviewed mod workspace.")
    return safe_path(Path(root.anchor), root.relative_to(root.anchor))


def _digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _target(root, relative):
    prefix = f"src/main/resources/data/{root.name}/"
    if relative != _MANIFEST and not (
        relative.startswith(prefix) and
        re.fullmatch(r"(?:recipe|advancement/recipes)/(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.json",
                     relative[len(prefix):])
    ):
        raise StateError("Only approved recipe resources can be removed.")
    return safe_path(root, relative)


def _replace(root, relative, expected, data, temp):
    """Stage the entire replacement, then recheck the destination immediately before use."""
    if data is not None:
        staged = safe_path(root, temp)
        stream = staged.open("xb")
        identity = None
        try:
            with stream:
                identity = _identity(staged)
                if stream.write(data) != len(data):
                    raise OSError("Incomplete removal write.")
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            if (_identity(safe_path(root, temp)) == identity
                    and data.startswith(staged.read_bytes())):
                staged.unlink()
            raise
    path = _target(root, relative)
    if _digest(_read(path)) != expected:
        raise StateError(_STALE)
    if data is None:
        path.unlink()
    else:
        staged = safe_path(root, temp)
        if staged.read_bytes() != data:
            raise StateError(_CONFLICT)
        staged.replace(path)


def recover(store, pid, journal):
    """Idempotent rollback. Keep the lock if a file no longer matches either known version."""
    root = _root(store, pid)
    temp = journal["temp"]
    if (str(root) != journal["root"] or not re.fullmatch(r"\.mod-orchestra/remove-[a-f0-9]{24}\.tmp", temp)
            or journal["directory"] != _identity(root)):
        raise StateError(_CONFLICT)
    writes = {}
    known = set()
    for rel, record in journal["files"].items():
        data = record["before"].encode("utf8")
        current = _read(_target(root, rel))
        known.update((_digest(data), record["after"]))
        if current != data:
            if _digest(current) != record["after"]:
                raise StateError(_CONFLICT)
            writes[rel] = (record["after"], data)
    # Staging is disposable, never an input to rollback. A crash can leave an
    # empty or partial write, which we cannot distinguish from a foreign file.
    # Preserve ambiguous bytes and use a fresh, exclusively created path.
    try:
        stage = safe_path(root, temp)
        if stage.exists():
            identity = _identity(stage)
            if (stage.is_file() and sha256_file(stage) in known
                    and _identity(safe_path(root, temp)) == identity):
                stage.unlink()
            else:
                temp = _staging_path()
    except (OSError, UnsafePath):
        temp = _staging_path()
    for rel, (expected, data) in writes.items():
        _replace(root, rel, expected, data, temp)
    if temp != journal["temp"]:
        store.add_event(pid, "controller", "REMOVAL_STAGING_RETAINED", {"path": journal["temp"]})


def _identity(path):
    st = path.stat()
    return [st.st_dev, st.st_ino]


def _staging_path():
    return f".mod-orchestra/remove-{secrets.token_hex(12)}.tmp"


def _approved(store, pid, payload):
    plan = chat.current_plan(store, pid)
    if (not plan or set(payload) != {"turn", "revision"} or plan.get("turn") != payload["turn"]
            or len(plan.get("steps", [])) != 1 or plan["steps"][0].get("action") != "remove"):
        raise StateError(_STALE)
    impact = removal.inspect(store, pid, plan["steps"][0]["card"])
    review = chat.removal_review(store, pid, plan, impact=impact)
    if not review or review["blocker"] or not payload["revision"] or review["revision"] != payload["revision"]:
        raise StateError(_STALE)
    return impact


def _prepare(root, impact, revision):
    """Capture exact UTF-8 bytes, including original line endings, before any write."""
    updates = {p: None for p in impact["delete"]}
    updates.update({p: text.encode("utf8") for p, text in impact["edits"].items()})
    before = {}
    for rel in [*updates, _MANIFEST]:
        raw = _read(_target(root, rel))
        if raw is None or _digest(raw) != impact["hashes"][rel]:
            raise StateError(_STALE)
        before[rel] = raw.decode("utf8")
    manifest = json.loads(before[_MANIFEST])
    edits = {p: _digest(updates[p]) for p in impact["edits"]}
    operations = fabric.source_operations(fabric.current_hashes(manifest), edits, removed=impact["delete"])
    updates[_MANIFEST] = fabric.revised_manifest(
        manifest, run_id="remove:" + revision, actor="controller",
        files=edits, removed=tuple(operations["removed"])).encode("utf8")
    temp = _staging_path()
    if safe_path(root, temp).exists():
        raise StateError(_CONFLICT)
    files = {p: {"before": before[p], "after": _digest(data)} for p, data in updates.items()}
    return {"root": str(root), "directory": _identity(root), "temp": temp, "files": files,
            "operations": operations}, updates


def execute(store: Store, pid: str, payload: dict) -> dict:
    """One reviewed local operation for all coding providers. No worker, command or build."""
    with execution(store, pid, "remove") as active:
        with store.tx() as con:
            local = ConversationTransaction(store, con)
            root = _root(local, pid)
            impact = _approved(local, pid, payload)
            journal, updates = _prepare(root, impact, payload["revision"])
            # Private to the live execution lock. Never put the journal into events or a backup.
            con.execute("UPDATE project_settings SET value_json=? WHERE project_id=? AND key='execution_lock'",
                        (json.dumps(active.lock | {"removal": journal}), pid))
        with store.tx() as con:
            local = ConversationTransaction(store, con)
            if (local.get_setting(pid, "execution_lock") != active.lock | {"removal": journal}
                    or _root(local, pid) != root or _identity(root) != journal["directory"]
                    or _approved(local, pid, payload) != impact):
                raise StateError(_STALE)
            for rel, data in updates.items():
                _replace(root, rel, impact["hashes"][rel], data, journal["temp"])
            if (any(_read(_target(root, rel)) != data for rel, data in updates.items())
                    or fabric.validate_generated(root)["status"] != "PASS"):
                raise StateError("The removal did not pass source verification.")
            card, recipe = impact["card"], impact["recipe"]
            modmap.retire_recipe(local, pid, card, recipe, payload["revision"], journal["operations"])
            from .dispatch import _reopen_build, _source_changed
            _source_changed(local, pid)
            _reopen_build(local, pid)
            con.execute("UPDATE approvals SET state='DENIED' WHERE project_id=? AND state IN ('PENDING','GRANTED')", (pid,))
            local.set_setting(pid, chat.PLAN_KEY, None, actor="controller")
            name = recipe.replace("_", " ").title()
            local.chat_add(pid, "system", f"Removed the {name} recipe. Use Test to try the change.",
                           meta={"removal": recipe})
            active._save(con)  # Dropping the journal commits the file operation with its catalog changes.
    return {"removed": recipe, "card": card, "operations": journal["operations"]}
