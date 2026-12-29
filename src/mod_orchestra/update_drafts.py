"""A private working copy of a built mod. The saved workspace never moves.

The registry, task IDs and mod ID stay the same. Switch roots and scoped state
in one transaction. The original rows are private to the controller, never an
importable backup or authority to run a process.
"""
from __future__ import annotations

import json
import re
import secrets
import shutil
from pathlib import Path

from . import backups, build, workflow
from .conversation import ConversationTransaction
from .execution import execution, safe_path
from .fabric import accept_changes
from .state import StateError, Store
from .validation import project_id


def _path(pid: str, key: str) -> Path:
    project_id(pid)
    if not re.fullmatch(r"[a-f0-9]{16}", key):
        raise StateError("Invalid update workspace.")
    return safe_path(workflow.PROJECTS.resolve(), f".drafts/{key}/{pid}")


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


def _copy(source: Path, target: Path, version: str, key: str) -> None:
    ignored = {".git", ".gradle", "build", "bin", "out", "run", "saves", ".minecraft",
               ".mod-orchestra/logs", ".mod-orchestra/runs"}
    todo = [source]
    while todo:
        for child in todo.pop().iterdir():
            rel = child.relative_to(source)
            if rel.as_posix().casefold() in ignored:
                continue
            safe_path(source, rel)
            if child.is_dir():
                todo.append(child)
            else:
                destination = safe_path(target, rel)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(child, destination)
    props = safe_path(target, "gradle.properties")
    content = re.sub(r"(?m)^version=.*$", "version=" + version, props.read_text(encoding="utf8"))
    props.write_text(content, encoding="utf8", newline="\n")
    accept_changes(target, run_id=f"draft-{key}", actor="controller", changed=["gradle.properties"])


def _remove(pid: str, key: str) -> None:
    root = _path(pid, key)
    if root.is_dir():
        workflow.rmtree_long(root)
    root.parent.rmdir()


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
            _copy(Path(source["root"]), root, draft["version"], key)
            with store.tx() as con:
                scoped = ConversationTransaction(store, con)
                rows = backups._rows(scoped, pid)
                con.executemany("INSERT INTO project_settings(project_id,key,value_json) VALUES(?,?,?)",
                                [(pid, "update_draft", json.dumps(draft)), (pid, "update_snapshot", json.dumps(rows))])
                con.execute("UPDATE projects SET root=?,status='SOURCE_GENERATED_UNVERIFIED' WHERE id=?", (str(root), pid))
                con.execute("DELETE FROM approvals WHERE project_id=?", (pid,))
                con.execute("DELETE FROM evidence WHERE project_id=?", (pid,))
                con.execute("DELETE FROM project_settings WHERE project_id=? AND key='update_pair'", (pid,))
                con.execute("UPDATE runs SET log_path=NULL, session_id=NULL WHERE project_id=?", (pid,))
                _reset_gates(scoped, pid)
                if build._source(scoped, pid, held=True)["version"] != draft["version"]:
                    raise StateError("Could not prepare the new mod version.")
                store.event(con, pid, "user", "UPDATE_STARTED", draft)
        except Exception:
            _remove(pid, key)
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
            if Path(scoped.project(pid)["root"]) != _path(pid, key):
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
            store.event(con, pid, "user", "UPDATE_DISCARDED", {**draft, "needs_rebuild": needs_rebuild})
        # Only remove our dedicated copy after the transaction succeeds.
        try:
            _remove(pid, key)
        except (OSError, StateError):
            store.add_event(pid, "controller", "DRAFT_CLEANUP_PENDING", {"key": key})
            return {"cleanup_pending": True, "needs_rebuild": needs_rebuild}
    return {"cleanup_pending": False, "needs_rebuild": needs_rebuild}
