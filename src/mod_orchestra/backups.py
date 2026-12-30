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
import secrets
import shutil
import time
import zipfile
from pathlib import Path

from .config import HOME
from .evidence import sha256_file
from .execution import execution, files_under, safe_path
from .fabric import _retry_windows_lock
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


def _check_project(current, pid: str, rows: dict) -> None:
    if (len(rows.get("projects") or []) != 1 or rows["projects"][0].get("id") != pid
            or any(rows["projects"][0].get(k) != current[k] for k in ("root", "created_at"))
            or any(r.get("project_id") != pid for table in BY_PROJECT for r in rows.get(table, []))):
        raise StateError("This backup is not of this project")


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
    _check_project(current, pid, rows)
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


_CHANGED = "Restore files changed. The original files and safety backup have been kept for review."


def _identity(path: Path) -> list[int]:
    stat = path.lstat()
    return [stat.st_dev, stat.st_ino]


def _contents(path: Path) -> dict:
    pending = [path]
    files = {}
    while pending:
        child = pending.pop()
        rel = child.relative_to(path)
        safe_path(path, rel)
        details = _identity(child)
        if child.is_dir():
            pending.extend(child.iterdir())
        else:
            details.extend([child.stat().st_mtime_ns, sha256_file(child)])
        files[rel.as_posix()] = details
    return files


def _signature(path: Path) -> str:
    """Bind one rename to the original entry and its entire contents, including empty folders."""
    return Store.digest("restore", _contents(path))


def _entries(root: Path, preserve_imports: bool) -> dict:
    entries = {}
    for entry in root.iterdir():
        if entry.name.casefold() in LEFT_OUT:
            continue
        safe_path(root, entry.name)
        if preserve_imports and entry == root / IMPORT_SCRATCH.parent:
            for child in entry.iterdir():
                if child != root / IMPORT_SCRATCH:
                    entries[child.relative_to(root).as_posix()] = _signature(child)
        else:
            entries[entry.name] = _signature(entry)
    return entries


def _move_entry(source: Path, target: Path, name: str, signature: str, *, reverse: bool) -> None:
    def move(*, retry):
        src = safe_path(source, name)
        dst = safe_path(target, name)
        if reverse and not src.exists():
            if not dst.exists() or _signature(dst) != signature:
                raise StateError(_CHANGED)
            return
        if dst.exists() or _signature(src) != signature:
            raise StateError(_CHANGED)
        dst.parent.mkdir(exist_ok=True)
        src.rename(dst)

    _retry_windows_lock(move)


def _transfer(source: Path, target: Path, entries: dict, *, reverse=False) -> None:
    """Move whole trees on one volume. A partially reversed transfer can be resumed."""
    for name, signature in entries.items():
        _move_entry(source, target, name, signature, reverse=reverse)


def _retire(work: Path, pending: dict, *, installed: bool) -> None:
    """Clean only the disposable side of a finished swap. Leave unfamiliar data alone."""
    try:
        if _identity(safe_path(work)) != pending["directory"]:
            return
        side = "old" if installed else "new"
        folder = safe_path(work, side)
        for name, signature in pending[side].items():
            path = safe_path(folder, name)
            contents = _contents(path)
            if Store.digest("restore", contents) != signature:
                continue
            # Remove only entries just verified. New files will prevent rmdir.
            for relative, details in reversed(contents.items()):
                child = safe_path(work, (path / relative).relative_to(work))
                if _identity(child) != details[:2]:
                    return
                if len(details) == 2:
                    child.rmdir()
                elif child.stat().st_mtime_ns == details[2] and sha256_file(child) == details[3]:
                    child.unlink()
                else:
                    return
        for side in ("old", "new"):
            folder = safe_path(work, side)
            parent = safe_path(folder, IMPORT_SCRATCH.parent)
            if pending["imports"] and parent.is_dir():
                parent.rmdir()
            folder.rmdir()
        work.rmdir()
    except (OSError, StateError):
        pass  # A locked or changed entry is never grounds to undo a committed restore.


def recover_restore(con, root: Path, pid: str, lock: dict) -> None:
    """Use only the live controller lock. A ZIP cannot supply this journal."""
    pending = lock["restore"]
    work = safe_path(_folder(pid), pending["folder"])
    installed = lock.get("installed", False)
    con.after_commit.append(lambda: _retire(work, pending, installed=installed))
    if installed:
        return
    if _identity(safe_path(root)) != pending["root"] or _identity(work) != pending["directory"]:
        raise StateError(_CHANGED)
    # Entries still in new were never installed (or have already been returned).
    new = safe_path(work, "new")
    transferred = {name: value for name, value in pending["new"].items() if not safe_path(new, name).exists()}
    _transfer(root, new, transferred)
    _transfer(safe_path(work, "old"), root, pending["old"], reverse=True)


def restore(store: Store, pid: str, bid: str) -> dict:
    """USER-ONLY: bring the project back to a backup. The present state is backed up first, so this can be undone."""
    store.project(pid)
    _busy(store, pid)
    with execution(store, pid, "restore") as active:
        return _restore_locked(store, pid, bid, active)


def _discard_unpack(work, pending, unpacked):
    """An extraction error must not erase a different file left in the scratch directory."""
    try:
        if _identity(safe_path(work)) != pending["directory"]:
            return
        for path, signature in unpacked.items():
            if _signature(safe_path(work, path.relative_to(work))) == signature:
                path.unlink()
        parents = {p for path in unpacked for p in path.relative_to(work / "new").parents}
        for rel in sorted(parents - {Path(".")}, key=lambda p: len(p.parts), reverse=True):
            safe_path(work, Path("new") / rel).rmdir()
        for side in ("new", "old"):
            if safe_path(work, side).is_dir():
                (work / side).rmdir()
        work.rmdir()
    except (OSError, StateError):
        pass


def _restore_locked(store: Store, pid: str, bid: str, active) -> dict:
    source = _path(pid, bid)
    project = store.project(pid)
    root = safe_path(Path(project["root"]))
    with zipfile.ZipFile(source) as z:
        manifest = json.loads(z.read("manifest.json")); rows = json.loads(z.read("state.json"))
        if manifest.get("project") != pid or manifest.get("format") != FORMAT:
            raise StateError("This backup is not of this project, or was made by another version of the tool")
        _check_project(project, pid, rows)
        names = [n for n in z.namelist() if n.startswith("workspace/") and not n.endswith("/")]
        for n in names:
            rel = Path(n[len("workspace/"):])
            if rel.anchor or ":" in str(rel) or ".." in rel.parts or not rel.parts or rel.parts[0].casefold() in LEFT_OUT:
                raise StateError(f"This backup holds a path it should not ({n})")
        # Legacy ZIPs may include import scratch. Never replace existing imports.
        preserve_imports = safe_path(root, IMPORT_SCRATCH).exists()
        if preserve_imports:
            names = [n for n in names if not Path(n[len("workspace/"):]).is_relative_to(IMPORT_SCRATCH)]
        before = _entries(root, preserve_imports) if root.exists() else {}
        safety = _create_locked(store, pid, f"before restoring {bid}", automatic=True)
        root.mkdir(parents=True, exist_ok=True)
        work = safe_path(_folder(pid), ".restore-" + secrets.token_hex(8))
        work.mkdir()
        new, old = work / "new", work / "old"
        pending = {"folder": work.name, "directory": _identity(work), "root": _identity(root),
                   "imports": preserve_imports, "old": before}
        unpacked = {}
        try:
            new.mkdir()
            old.mkdir()
            for n in names:
                dest = safe_path(new, n[len("workspace/"):])
                dest.parent.mkdir(parents=True, exist_ok=True)
                with z.open(n) as src:
                    identity = None
                    try:
                        with dest.open("xb") as out:
                            identity = _identity(dest)
                            shutil.copyfileobj(src, out)
                    finally:
                        if identity is not None and _identity(dest) == identity:
                            unpacked[dest] = _signature(dest)
            pending["new"] = _entries(new, preserve_imports)
            if set(files_under(work, "new")) != unpacked.keys() or any(_signature(p) != sig for p, sig in unpacked.items()):
                raise StateError(_CHANGED)
            if _entries(root, preserve_imports) != before:
                raise StateError(_CHANGED)
            # Commit the recovery information independently before the first rename.
            active.lock["restore"] = pending
            with store.tx() as con:
                active._save(con)
        except BaseException:
            _discard_unpack(work, pending, unpacked)
            raise
        try:
            with store.tx() as con:
                _put_back(con, pid, rows)
                _transfer(root, old, before)
                _transfer(new, root, pending["new"])
                if _entries(root, preserve_imports) != pending["new"] or _entries(old, preserve_imports) != before:
                    raise StateError(_CHANGED)
                store.event(con, pid, "user", "BACKUP_RESTORED", {"backup": bid, "files": len(names), "undo": safety["id"]})
                # On restart the marker and the restored database always agree.
                con.execute("UPDATE project_settings SET value_json=? WHERE project_id=? AND key='execution_lock'",
                            (json.dumps(active.lock | {"installed": True}), pid))
        except BaseException:
            try:
                with store.tx() as con:
                    # A post-commit callback can raise after SQLite persisted the install.
                    recover_restore(con, root, pid, active.restore_journal(con))
                    con.execute("UPDATE project_settings SET value_json=? WHERE project_id=? AND key='execution_lock'",
                                (json.dumps({k: v for k, v in active.lock.items() if k != "restore"}), pid))
            except BaseException as exc:
                active.lock["uncertain"] = True
                raise StateError("Could not finish undoing the restore. Resolve any file locks, then recover the project.") from exc
            raise
        _retire(work, pending, installed=True)
    return {"restored": bid, "files": len(names), "status": store.project(pid)["status"], "undo": safety["id"], "note": manifest.get("note", "")}
