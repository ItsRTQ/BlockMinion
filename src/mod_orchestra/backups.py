"""Backups: a point a project can be brought back to.

Before a change the user is not sure about, they make a backup; if the change goes wrong, they restore it and the
project is what it was: the same files and the same record (spec, cards, tasks, chat, evidence, what coders made).
A backup is one zip under `<home>/backups/<project>/`, outside the workspace, holding

- `workspace/…`: the project's files, without what is rebuilt or is not the mod's (`.gradle`, `build`, `run`), and
- `state.json`: every row of the Footprint that belongs to the project, table by table.

Restoring first makes a backup of the present state (so a restore can itself be undone), then puts the files and the rows
back. The folders a backup leaves out are left as they are on disk: the Gradle caches stay, and so do the worlds in `run`.
Evidence comes back as history only. Build output, active approvals, locks and world update verification cannot be restored.

USER-ONLY, both ways. Nothing here runs while a worker of the project is running: its files would be half written.
"""
from __future__ import annotations

import json
import shutil
import time
import zipfile
from pathlib import Path

from .config import HOME
from .execution import execution, safe_path
from .state import Store, StateError, _token
from .validation import InputError

BACKUPS = HOME / "backups"
LEFT_OUT = (".gradle", "build", "run")          # top-level folders of a workspace that a backup neither takes nor replaces
IMPORT_SCRATCH = Path(".mod-orchestra/imports")  # use platform path equality for this legacy staging area
FORMAT = 1
MAX_NOTE = 200
BY_PROJECT = ("events", "tasks", "approvals", "evidence", "runs", "project_settings", "feature_cards", "chat")
BY_TASK = {"task_instructions": ("task_id",), "task_edges": ("predecessor", "successor")}
LIVE_SETTINGS = {"execution_lock", "update_pair", "update_draft", "update_snapshot", "runtime_scratch"}


def _folder(pid: str) -> Path:
    return BACKUPS / pid


def _busy(store: Store, pid: str) -> None:
    running = [t["id"] for t in store.tasks(pid) if t["state"] in ("LEASED", "RUNNING")]
    if running:
        raise StateError(f"A worker is running ({running[0]}): wait for it to finish, its files are being written")


def _rows(store: Store, pid: str, *, for_update: bool = False) -> dict:
    """Every row of the project, by table. Columns are kept by name, so a later version of the tool can tell what it is given."""
    out: dict[str, list[dict]] = {}
    with store.tx() as con:
        out["projects"] = [dict(r) for r in con.execute("SELECT * FROM projects WHERE id=?", (pid,))]
        for table in BY_PROJECT:
            out[table] = [dict(r) for r in con.execute(f"SELECT * FROM {table} WHERE project_id=? ORDER BY rowid", (pid,))]
        excluded = LIVE_SETTINGS - {"runtime_scratch"} if for_update else LIVE_SETTINGS
        out["project_settings"] = [r for r in out["project_settings"] if r["key"] not in excluded]
        for table, cols in BY_TASK.items():
            where = " OR ".join(f"{c} IN (SELECT id FROM tasks WHERE project_id=?)" for c in cols)
            out[table] = [dict(r) for r in con.execute(f"SELECT * FROM {table} WHERE {where} ORDER BY rowid", (pid,) * len(cols))]
    return out


def _files(root: Path):
    if not root.is_dir():
        return
    folders = [root]
    while folders:
        for path in sorted(folders.pop().iterdir()):
            rel = path.relative_to(root)
            if rel.as_posix().casefold() in LEFT_OUT or rel == IMPORT_SCRATCH:
                continue
            safe_path(root, rel)
            if path.is_dir():
                folders.append(path)
            else:
                yield path, rel.as_posix()


def create(store: Store, pid: str, note: str = "", *, automatic: bool = False) -> dict:
    """USER-ONLY: make a backup of the project as it is now."""
    store.project(pid)
    _busy(store, pid)
    with execution(store, pid, "backup"):
        return _create_locked(store, pid, note, automatic=automatic)


def _create_locked(store: Store, pid: str, note: str, *, automatic: bool) -> dict:
    if store.get_setting(pid, "update_draft"):
        raise StateError("Return to the saved version before backing up or restoring this project.")
    project = store.project(pid)
    note = " ".join((note or "").split())[:MAX_NOTE]
    root = safe_path(Path(project["root"]))
    bid = time.strftime("%Y%m%d-%H%M%S") + "-" + _token(3).lower().replace("-", "x").replace("_", "x")
    folder = _folder(pid); folder.mkdir(parents=True, exist_ok=True)
    target, partial = folder / f"{bid}.zip", folder / f"{bid}.zip.part"
    count = size = 0
    manifest = {"format": FORMAT, "id": bid, "project": pid, "name": project["name"], "status": project["status"], "note": note,
                "automatic": automatic, "created_at": time.time(), "left_out": [*LEFT_OUT, IMPORT_SCRATCH.as_posix()]}
    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as z:
            for path, rel in _files(root):
                z.write(path, "workspace/" + rel); count += 1; size += path.stat().st_size
            z.writestr("state.json", json.dumps(_rows(store, pid), sort_keys=True))
            z.writestr("manifest.json", json.dumps(manifest | {"files": count, "bytes": size}, sort_keys=True))
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    store.add_event(pid, "user", "BACKUP_MADE", {"backup": bid, "files": count, "note": note, "automatic": automatic})
    return manifest | {"files": count, "bytes": size, "zip_bytes": target.stat().st_size}


def _path(pid: str, bid: str) -> Path:
    if not bid or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in bid):
        raise InputError("That is not a backup id")
    path = _folder(pid) / f"{bid}.zip"
    if not path.is_file():
        raise StateError(f"No backup {bid!r} of {pid}")
    return path


def listing(store: Store, pid: str) -> list[dict]:
    """The project's backups, newest first."""
    store.project(pid)
    out = []
    for path in sorted(_folder(pid).glob("*.zip"), reverse=True) if _folder(pid).is_dir() else []:
        try:
            with zipfile.ZipFile(path) as z:
                m = json.loads(z.read("manifest.json"))
        except (zipfile.BadZipFile, KeyError, ValueError, OSError):
            continue   # not one of ours, or damaged: never offered
        if m.get("project") == pid and m.get("id") == path.stem:
            out.append({k: m.get(k) for k in ("id", "name", "status", "note", "automatic", "created_at", "files", "bytes")} | {"zip_bytes": path.stat().st_size})
    return out


def remove(store: Store, pid: str, bid: str) -> dict:
    """USER-ONLY: delete one backup."""
    store.project(pid)
    if store.get_setting(pid, "update_draft"):
        raise StateError("Return to the saved version before deleting backups.")
    _path(pid, bid).unlink()
    store.add_event(pid, "user", "BACKUP_DELETED", {"backup": bid})
    return {"deleted": bid}


def _put_back(con, pid: str, rows: dict, *, discard_update: bool = False) -> None:
    """Replace the project's rows with the backup's, inside one transaction (all of it or none of it)."""
    known = {t: [(r["name"], r["type"].upper(), r["pk"]) for r in con.execute(f"PRAGMA table_info({t})")] for t in ("projects", *BY_PROJECT, *BY_TASK)}
    for table, items in rows.items():
        if table not in known:
            raise StateError(f"This backup holds a table this version does not have ({table}): it was made by another version of the tool")
        names = {n for n, _, _ in known[table]}
        strange = sorted({k for item in items for k in item} - names)
        if strange:
            raise StateError(f"This backup holds columns this version does not have ({table}: {', '.join(strange)}): it was made by another version of the tool")
    current = con.execute("SELECT root,created_at FROM projects WHERE id=?", (pid,)).fetchone()
    if (len(rows.get("projects") or []) != 1 or rows["projects"][0].get("id") != pid
            or any(rows["projects"][0].get(k) != current[k] for k in ("root", "created_at"))
            or any(r.get("project_id") != pid for table in BY_PROJECT for r in rows.get(table, []))):
        raise StateError("This backup is not of this project")
    # A snapshot is never authority to run a process. Apply the same rule to older backups.
    lock = con.execute("SELECT value_json FROM project_settings WHERE project_id=? AND key='execution_lock'", (pid,)).fetchone()
    if not lock or json.loads(lock[0])["operation"] != ("discard_update" if discard_update else "restore"):
        raise StateError("A restore requires the project execution lock.")
    # Runtime receipts belong to the local workspace. A backup can never supply them.
    excluded = LIVE_SETTINGS - {"runtime_scratch"} if discard_update else LIVE_SETTINGS
    rows["project_settings"] = [r for r in rows.get("project_settings", []) if r["key"] not in excluded]
    if not discard_update:
        local = con.execute("SELECT * FROM project_settings WHERE project_id=? AND key='runtime_scratch'", (pid,)).fetchone()
        if local:
            rows["project_settings"].append(dict(local))
    rows["evidence"] = [r for r in rows.get("evidence", []) if r["level"] != "UPDATE_REHEARSAL"]
    for approval in rows.get("approvals", []):
        if approval["state"] in ("PENDING", "GRANTED"):
            approval["state"] = "DENIED"
    if not discard_update and rows["projects"][0]["status"] in ("BUILD_PASSED_GAME_UNTESTED", "GAME_VERIFIED"):
        rows["projects"][0]["status"] = "SOURCE_GENERATED_UNVERIFIED"
    for table, cols in BY_TASK.items():
        con.execute(f"DELETE FROM {table} WHERE " + " OR ".join(f"{c} IN (SELECT id FROM tasks WHERE project_id=?)" for c in cols), (pid,) * len(cols))
    for table in ("project_settings", "chat", "feature_cards", "runs", "evidence", "approvals", "events", "tasks"):
        con.execute(f"DELETE FROM {table} WHERE project_id=?", (pid,))
    con.execute("DELETE FROM projects WHERE id=?", (pid,))
    for table in ("projects", "tasks", "task_edges", "task_instructions", "events", "approvals", "evidence", "runs", "project_settings", "feature_cards", "chat"):
        counters = {n for n, kind, pk in known[table] if pk and kind == "INTEGER"}   # ids the database hands out
        for item in rows.get(table) or []:
            cols = list(item)
            taken = counters and any(con.execute(f"SELECT 1 FROM {table} WHERE {c}=?", (item[c],)).fetchone() for c in counters if c in item)
            if taken:   # another project was given this number since (it can happen after an earlier restore): this row gets a new one
                cols = [c for c in cols if c not in counters]
            con.execute(f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})", [item[c] for c in cols])
    # Keep the live controller's lock in the same transaction while files are replaced.
    con.execute("INSERT INTO project_settings(project_id,key,value_json) VALUES(?,'execution_lock',?)", (pid, lock[0]))


def restore(store: Store, pid: str, bid: str) -> dict:
    """USER-ONLY: bring the project back to a backup. The present state is backed up first, so this can be undone."""
    store.project(pid)
    _busy(store, pid)
    with execution(store, pid, "restore"):
        return _restore_locked(store, pid, bid)


def _restore_locked(store: Store, pid: str, bid: str) -> dict:
    source = _path(pid, bid)
    root = safe_path(Path(store.project(pid)["root"]))
    with zipfile.ZipFile(source) as z:
        manifest = json.loads(z.read("manifest.json")); rows = json.loads(z.read("state.json"))
        if manifest.get("project") != pid or manifest.get("format") != FORMAT:
            raise StateError("This backup is not of this project, or was made by another version of the tool")
        names = [n for n in z.namelist() if n.startswith("workspace/") and not n.endswith("/")]
        for n in names:   # nothing leaves the workspace, and nothing lands in a folder a backup does not own
            rel = Path(n[len("workspace/"):])
            if rel.anchor or ":" in str(rel) or ".." in rel.parts or not rel.parts or rel.parts[0].casefold() in LEFT_OUT:
                raise StateError(f"This backup holds a path it should not ({n})")
        # An old ZIP can still supply its original import folder. Never replace
        # an existing one, since the new safety backup intentionally excludes it.
        preserve_imports = safe_path(root, IMPORT_SCRATCH).exists()
        if preserve_imports:
            names = [n for n in names if not Path(n[len("workspace/"):]).is_relative_to(IMPORT_SCRATCH)]
        safety = _create_locked(store, pid, f"before restoring {bid}", automatic=True)
        staging = _folder(pid) / f".restoring-{bid}"
        if staging.exists():
            shutil.rmtree(staging)
        try:
            for n in names:
                dest = staging / n[len("workspace/"):]
                dest.parent.mkdir(parents=True, exist_ok=True)
                with z.open(n) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
            with store.tx() as con:
                _put_back(con, pid, rows)
            root.mkdir(parents=True, exist_ok=True)
            for entry in list(root.iterdir()):
                if entry.name.casefold() in LEFT_OUT:
                    continue
                if entry == root / IMPORT_SCRATCH.parent and preserve_imports:
                    # Keep any pre-existing legacy imports outside the restore boundary.
                    for item in entry.iterdir():
                        if item != root / IMPORT_SCRATCH:
                            shutil.rmtree(item) if item.is_dir() else item.unlink()
                    continue
                shutil.rmtree(entry) if entry.is_dir() and not entry.is_symlink() else entry.unlink()
            for entry in (list(staging.iterdir()) if staging.is_dir() else []):
                destination = root / entry.name
                if destination == root / IMPORT_SCRATCH.parent and destination.is_dir():
                    for item in entry.iterdir():
                        shutil.move(str(item), str(destination / item.name))
                else:
                    shutil.move(str(entry), str(destination))
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    store.add_event(pid, "user", "BACKUP_RESTORED", {"backup": bid, "files": len(names), "undo": safety["id"]})
    return {"restored": bid, "files": len(names), "status": store.project(pid)["status"], "undo": safety["id"], "note": manifest.get("note", "")}
