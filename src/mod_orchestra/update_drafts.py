"""A private working copy of a built mod. The saved workspace never moves.

The registry, task IDs and mod ID stay the same. Switch roots and scoped state
in one transaction. The original rows are private to the controller, never an
importable backup or authority to run a process.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import shutil
from pathlib import Path

from . import backups, build, workflow
from .conversation import ConversationTransaction
from .execution import execution, safe_path
from .evidence import sha256_file
from .fabric import revised_manifest
from .state import StateError, Store
from .validation import project_id


def _path(pid: str, key: str) -> Path:
    project_id(pid)
    if not re.fullmatch(r"[a-f0-9]{16}", key):
        raise StateError("Invalid update workspace.")
    return safe_path(workflow.PROJECTS.absolute(), f".drafts/{key}/{pid}")


def workspace_root(store: Store, pid: str) -> Path:
    draft = store.get_setting(pid, "update_draft")
    return _path(pid, draft["key"]) if draft else workflow.PROJECTS.resolve() / pid


def _next_version(version: str) -> str:
    match = re.fullmatch(r"(\d+\.\d+\.)(\d+)", version)
    if match:
        candidate = match[1] + str(int(match[2]) + 1)
        if len(candidate) <= 80:
            return candidate
    suffix = "-update2" if version.endswith("-update") else "-update"
    return version[:80 - len(suffix)] + suffix


def view(store: Store, pid: str, release: dict) -> dict:
    """Only expose the draft identity and what the user would discard."""
    with store.tx() as con:
        scoped = ConversationTransaction(store, con)
        draft = scoped.get_setting(pid, "update_draft")
        if not draft:
            return {"next_version": _next_version(release["version"])} if release["package"]["enabled"] else {}
        # Bind the dialog to this generation of the draft, including new chat
        # messages and changes saved from another tab while the dialog is open.
        latest = con.execute("SELECT (SELECT MAX(id) FROM events WHERE project_id=?),"
                             "(SELECT MAX(id) FROM chat WHERE project_id=?)", (pid, pid)).fetchone()
        from . import rehearsal
        public = {k: draft[k] for k in ("key", "base_version", "base_revision", "version")}
        return {**public, "revision": Store.digest("discard", {"draft": draft, "latest": tuple(latest)}),
                "rehearsal": rehearsal.view(scoped, pid, draft, release)}


def _signature(path: Path) -> list:
    stat = path.lstat()
    identity = [stat.st_dev, stat.st_ino]
    if not path.is_dir():
        identity.extend([stat.st_mtime_ns, stat.st_size, sha256_file(path)])
    return identity


def _withdraw_partial(target, rel, created, src):
    """Only withdraw our own unchanged prefix. Never adopt a replacement file."""
    path = safe_path(target, rel)
    current = path.lstat()
    if not os.path.samestat(created, current):
        return
    src.seek(0)
    with path.open("rb") as partial:
        while chunk := partial.read(65536):
            if chunk != src.read(len(chunk)):
                return
    now = safe_path(target, rel).lstat()
    if os.path.samestat(current, now) and (now.st_size, now.st_mtime_ns) == (current.st_size, current.st_mtime_ns):
        path.unlink()


def _copy_entry(child, target, rel, replacement, remember):
    destination = safe_path(target, rel)
    with child.open("rb") if replacement is None else io.BytesIO(replacement) as src:
        created = None
        try:
            with destination.open("xb") as out:
                created = os.fstat(out.fileno())
                shutil.copyfileobj(src, out)
            if replacement is None:
                if not os.path.samestat(created, safe_path(target, rel).lstat()):
                    raise StateError("Draft file was replaced during copying.")
                shutil.copystat(child, destination)
            if not os.path.samestat(created, safe_path(target, rel).lstat()):
                raise StateError("Draft file was replaced during copying.")
            remember(destination)
        except BaseException:
            if created is not None:
                _withdraw_partial(target, rel, created, src)
            raise


def _copy(source: Path, target: Path, version: str, key: str, store: Store) -> None:
    """Journal new files outside the draft. A stopped copy never owns a pre-existing file."""
    ignored = {".git", ".gradle", "build", "bin", "out", "run", "saves", ".minecraft",
               ".mod-orchestra/logs", ".mod-orchestra/runs"}
    prefix = _COPY_FILE + key + ":"

    def remember(path):
        store.set_global(prefix + path.relative_to(target.parent).as_posix(), _signature(path))

    # Prepare both version changes before copying. Never truncate a journaled file.
    props = Path("gradle.properties")
    manifest = Path(".mod-orchestra/generation-manifest.json")
    content = safe_path(source, props).read_text(encoding="utf8")
    revised = re.sub(r"(?m)^version=.*$", "version=" + version, content).encode()
    metadata = json.loads(safe_path(source, manifest).read_bytes())
    change = revised_manifest(metadata, run_id=f"draft-{key}", actor="controller",
                              files={props.name: hashlib.sha256(revised).hexdigest()})
    replacements = {props: revised, manifest: change.encode()}
    todo = [source]
    while todo:
        for child in todo.pop().iterdir():
            rel = child.relative_to(source)
            if rel.as_posix().casefold() in ignored or rel == backups.IMPORT_SCRATCH:
                continue
            safe_path(source, rel)
            if child.is_dir():
                destination = safe_path(target, rel)
                destination.mkdir()
                remember(destination)
                todo.append(child)
            else:
                _copy_entry(child, target, rel, replacements.get(rel), remember)


def _remove(pid: str, key: str) -> None:
    root = _path(pid, key)
    if root.is_dir():
        workflow.rmtree_long(root)
    root.parent.rmdir()


_CLEANUP = "discarded-draft:"
_COPY_FILE = "creating-draft-file:"
_MAX_RETRIES = 2
_PROTECTED = {"build", ".gradle", "run", "saves", "world", "playerdata", "level.dat", "backup", "backups", ".minecraft"}


def _inventory(root: Path, *, retry: bool = False) -> dict:
    """Bind a retry to the exact disposable files present at confirmation.

    The immediate, explicit discard also covers test runs and build outputs.
    A later automatic retry never receives permission for those trees.
    """
    # Include the unique key directory, even if only its final rmdir failed.
    pending = [root.parent]
    files = {}
    while pending:
        path = pending.pop()
        rel = path.relative_to(root.parent)
        safe_path(root.parent, rel)
        if path == root.parent or path.is_dir():
            for child in path.iterdir():
                if ((path == root.parent and child != root) or child.name.casefold() in _PROTECTED
                        or child.suffix.casefold() in {".zip", ".bak", ".recovery"}):
                    if retry:
                        raise StateError("Protected content in the discarded workspace.")
                    continue
                pending.append(child)
        files[rel.as_posix()] = _signature(path)
    return files


def _forget(con, key: str) -> None:
    con.execute("DELETE FROM settings WHERE key=?", (_CLEANUP + key,))
    if re.fullmatch("[a-f0-9]{16}", key):
        con.execute("DELETE FROM settings WHERE key GLOB ?", (_COPY_FILE + key + ":*",))


def _retry(store: ConversationTransaction, name: str, record: dict) -> None:
    if not isinstance(record, dict) or not isinstance(record.get("files"), dict):
        return
    pid, key = record["pid"], name[len(_CLEANUP):]
    root = _path(pid, key)
    if not root.parent.exists():
        return
    project = store.project(pid)
    if project["created_at"] != record["created"] or Path(project["root"]) != workflow.PROJECTS.resolve() / pid:
        return
    expected = record["files"].copy()
    if record.get("copying"):
        prefix = _COPY_FILE + key + ":"
        for path, signature in store.connection.execute("SELECT key,value_json FROM settings WHERE key GLOB ?",
                                                        (prefix + "*",)):
            expected[path[len(prefix):]] = json.loads(signature)
    current = _inventory(root, retry=True)
    if any(expected.get(rel) != signature for rel, signature in current.items()):
        return  # A changed or additional file permanently cancels this retry.
    # Only delete individually verified names, never recursively sweep the tree.
    for rel in reversed(current):
        path = safe_path(root.parent, rel)
        if _signature(path) != current[rel]:
            return
        if path.is_dir():
            path.rmdir()
        else:
            path.unlink()


def retry_cleanup(store: Store) -> None:
    """Retry only recorded copies and discards, outside any active project operation."""
    with store.tx() as con:
        local = ConversationTransaction(store, con)
        rows = con.execute("SELECT key,value_json FROM settings WHERE key GLOB ?", (_CLEANUP + "*",)).fetchall()
        for name, data in rows:
            key = name[len(_CLEANUP):]
            try:
                record = json.loads(data)
                pid = project_id(record["pid"])
                if local.get_setting(pid, "execution_lock") or local.get_setting(pid, "update_draft"):
                    continue
                attempts = record.get("attempts", 0)
                if type(attempts) is int and 0 <= attempts < _MAX_RETRIES:
                    try:
                        _retry(local, name, record)
                    except (PermissionError, BlockingIOError) as exc:
                        transient = getattr(exc, "winerror", None) in (5, 32, 33) or isinstance(exc, BlockingIOError)
                        if transient and attempts + 1 < _MAX_RETRIES:
                            local.set_global(name, record | {"attempts": attempts + 1})
                            continue
            except (OSError, StateError, KeyError, TypeError, ValueError, RecursionError):
                pass  # Invalid or unsafe receipt. Leave the files alone.
            _forget(con, key)


def _reset_gates(store: Store, pid: str) -> None:
    """Neither gate may claim completion or evidence from the previous build."""
    with store.tx() as con:
        con.execute("UPDATE tasks SET state='BACKLOG', version=version+1, evidence_json='[]', last_error=NULL, "
                    "lease_owner=NULL, lease_expiry=NULL WHERE project_id=? AND id IN (?,?)",
                    (pid, f"{pid}:BUILD", f"{pid}:GAME"))
    store.refresh_ready(pid)


def start(store: Store, pid: str, *, version: str, revision: str, confirmed: bool) -> dict:
    if confirmed is not True:
        raise StateError("Confirm starting an update draft first.")
    with execution(store, pid, "start_update"):
        if store.get_setting(pid, "update_draft"):
            raise StateError("An update draft is already open.")
        source, outputs = build._verified(store, pid, held=True)
        if source["version"] != version or outputs["revision"] != revision:
            raise StateError("The selected release changed. Review it again.")
        key = secrets.token_hex(8)
        draft = {"key": key, "base_version": version, "base_revision": revision, "version": _next_version(version)}
        from . import rehearsal
        draft["base_jar"] = outputs["artifact_sha256"]
        draft["base_run"] = rehearsal.source_run(store, pid, Path(source["root"]))
        root = _path(pid, key)
        root.parent.mkdir(parents=True, exist_ok=False)
        try:
            root.mkdir()
            store.set_global(_CLEANUP + key, {"pid": pid, "created": store.project(pid)["created_at"],
                                              "copying": True, "files": {".": _signature(root.parent),
                                                                       pid: _signature(root)}})
            _copy(Path(source["root"]), root, draft["version"], key, store)
            with store.tx() as con:
                scoped = ConversationTransaction(store, con)
                rows = backups._rows(scoped, pid, for_update=True)
                con.executemany("INSERT INTO project_settings(project_id,key,value_json) VALUES(?,?,?)",
                                [(pid, "update_draft", json.dumps(draft)), (pid, "update_snapshot", json.dumps(rows))])
                con.execute("UPDATE projects SET root=?,status='SOURCE_GENERATED_UNVERIFIED' WHERE id=?", (str(root), pid))
                con.execute("DELETE FROM approvals WHERE project_id=?", (pid,))
                con.execute("DELETE FROM evidence WHERE project_id=?", (pid,))
                con.execute("DELETE FROM project_settings WHERE project_id=? AND key='update_pair'", (pid,))
                con.execute("DELETE FROM project_settings WHERE project_id=? AND key='runtime_scratch'", (pid,))
                con.execute("UPDATE runs SET log_path=NULL, session_id=NULL WHERE project_id=?", (pid,))
                _reset_gates(scoped, pid)
                if build._source(scoped, pid, held=True)["version"] != draft["version"]:
                    raise StateError("Could not prepare the new mod version.")
                store.event(con, pid, "user", "UPDATE_STARTED", draft)
                _forget(con, key)
        except Exception:
            # This execution still owns the lock. Never sweep files that appeared during copying.
            with store.tx() as con:
                local = ConversationTransaction(store, con)
                record = local.get_global(_CLEANUP + key)
                if record and not local.get_setting(pid, "update_draft"):
                    try:
                        _retry(local, _CLEANUP + key, record)
                    except OSError:
                        pass
                    else:
                        _forget(con, key)
            raise
    return draft


def discard(store: Store, pid: str, *, key: str, revision: str, confirmed: bool) -> dict:
    if confirmed is not True:
        raise StateError("Confirm discarding this update draft first.")
    with execution(store, pid, "discard_update"):
        with store.tx() as con:
            scoped = ConversationTransaction(store, con)
            draft = scoped.get_setting(pid, "update_draft")
            if not draft or key != draft["key"] or revision != view(scoped, pid, {})["revision"]:
                raise StateError("The update draft changed. Review it again.")
            project = scoped.project(pid)
            root = _path(pid, key)
            if Path(project["root"]) != root:
                raise StateError("The update workspace changed.")
            stable = safe_path(workflow.PROJECTS.resolve(), pid)
            rows = scoped.get_setting(pid, "update_snapshot")
            if not stable.is_dir() or not rows or Path(rows["projects"][0]["root"]) != stable:
                raise StateError("The saved version is missing. The draft has been kept.")
            con.execute("UPDATE projects SET root=? WHERE id=?", (str(stable), pid))
            backups._put_back(con, pid, rows, discard_update=True)
            # A missing JAR or an externally edited original must not strand
            # the user without either version. Roll back the entire switch.
            needs_rebuild = build.saved_build_needs_rebuild(scoped, pid, draft["base_revision"])
            if needs_rebuild:
                con.execute("UPDATE projects SET status='SOURCE_GENERATED_UNVERIFIED' WHERE id=?", (pid,))
                _reset_gates(scoped, pid)
            # Local settings are never restored from a ZIP. Commit the receipt
            # with the root switch so a crash cannot strand an untracked draft.
            try:
                receipt = {"pid": pid, "created": project["created_at"], "files": _inventory(root)}
            except (OSError, StateError):
                receipt = None  # No automatic cleanup authority for unreadable or linked contents.
            if receipt:
                con.execute("INSERT INTO settings(key,value_json) VALUES(?,?)", (_CLEANUP + key, json.dumps(receipt)))
            store.event(con, pid, "user", "UPDATE_DISCARDED", {**draft, "needs_rebuild": needs_rebuild})
        # Only remove our dedicated copy after the transaction succeeds.
        try:
            _remove(pid, key)
        except (OSError, StateError):
            store.add_event(pid, "controller", "DRAFT_CLEANUP_PENDING", {"key": key})
            return {"cleanup_pending": True, "needs_rebuild": needs_rebuild}
        if receipt:
            store.set_global(_CLEANUP + key, None)
    return {"cleanup_pending": False, "needs_rebuild": needs_rebuild}
