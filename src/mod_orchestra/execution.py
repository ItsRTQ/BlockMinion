"""Controller execution lock and filesystem boundaries shared by build and game operations."""
from __future__ import annotations
import json
import os
import stat
from contextlib import contextmanager
from pathlib import Path

from .state import StateError, Store


class UnsafePath(StateError):
    """Keep a relative label for local diagnostics. Never expose a link target."""
    def __init__(self, message: str, relative: str | None = None):
        self.relative = relative
        super().__init__(message)


def safe_path(root: Path, relative: str | Path = ".") -> Path:
    """Do not follow a link, a junction or an alias to another file, including on a write."""
    rel = Path(relative)
    if rel.anchor or ".." in rel.parts or ":" in str(rel):
        raise UnsafePath("Unsafe path outside the workspace")
    path = root
    for part in ("", *rel.parts):
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not (stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1))):
            raise UnsafePath(f"Unsafe link or special file in the workspace: {path.name}",
                             path.relative_to(root).as_posix() if path != root else None)
    return path


def files_under(root: Path, relative: str):
    """Validate ancestors once, then inspect every entry before descending."""
    start = safe_path(root, relative)
    if not start.exists():
        return
    if not start.is_dir():
        raise StateError(f"Expected an isolated directory at {relative}")
    todo = [start]
    while todo:
        for entry in todo.pop().iterdir():
            path = safe_path(root, entry.relative_to(root))
            if path.is_dir():
                todo.append(path)
            else:
                yield path


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        # os.kill(pid, 0) on Windows can terminate the process. Query a wait handle instead.
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() != 87  # access denied is not proof of termination
        try:
            return kernel.WaitForSingleObject(wintypes.HANDLE(handle), 0) != 0
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def needs_recovery(lock: dict) -> bool:
    return bool(lock) and (lock.get("uncertain") or not _alive(lock["owner"]))


def reconcile_execution(store: Store, pid: str, *, confirmed_stopped: bool) -> dict:
    """A crash is not a lease expiry. Never clear a live controller or a known live child."""
    with store.tx() as con:
        row = con.execute("SELECT value_json FROM project_settings WHERE project_id=? AND key='execution_lock'", (pid,)).fetchone()
        lock = json.loads(row[0]) if row else {}
        if confirmed_stopped is not True or not needs_recovery(lock) or _alive(lock.get("child")):
            raise StateError("Confirm the previous execution and all its child processes have stopped before recovery.")
        if lock.get("operation") == "restore" and lock.get("restore"):
            from .backups import recover_restore
            root = Path(con.execute("SELECT root FROM projects WHERE id=?", (pid,)).fetchone()[0])
            recover_restore(con, root, pid, lock)
            lock.pop("restore")
        if lock.get("operation") == "remove" and lock.get("removal"):
            from .conversation import ConversationTransaction
            from .removal_apply import recover
            recover(ConversationTransaction(store, con), pid, lock.pop("removal"))
        con.execute("DELETE FROM project_settings WHERE project_id=? AND key='execution_lock'", (pid,))
        con.execute("UPDATE approvals SET state='DENIED' WHERE project_id=? AND state IN ('PENDING','GRANTED')", (pid,))
        store.event(con, pid, "user", "EXECUTION_RECONCILED", lock)
    return {"project": pid, "recovered": True}


class Execution:
    def __init__(self, store: Store, pid: str, operation: str):
        self.store, self.pid = store, pid
        self.lock = {"owner": os.getpid(), "operation": operation}

    def _save(self, con):
        con.execute("INSERT OR REPLACE INTO project_settings(project_id,key,value_json) VALUES(?,'execution_lock',?)",
                    (self.pid, json.dumps(self.lock)))

    def restore_journal(self, con, *, allow_resolved=False):
        """Only the durable marker tells us which side of the restore committed."""
        row = con.execute("SELECT value_json FROM project_settings WHERE project_id=? AND key='execution_lock'",
                          (self.pid,)).fetchone()
        persisted = json.loads(row[0]) if row else None
        expected = {k: v for k, v in self.lock.items() if k != "uncertain"}
        if persisted == expected or persisted == expected | {"installed": True}:
            return persisted
        if allow_resolved and persisted == {k: v for k, v in expected.items() if k != "restore"}:
            return persisted  # A cleanup callback failed after the recovery commit.
        raise StateError("The restore journal changed. Keep the files for review.")

    def _started(self, process_id: int):
        self.lock["child"] = process_id
        with self.store.tx() as con:
            self._save(con)
            self.store.event(con, self.pid, "controller", "PROCESS_STARTED", self.lock)

    def run(self, runner, cmd, **kwargs):
        result = runner(cmd, on_started=self._started, **kwargs)
        if result.get("exit_code") is None or result.get("terminated") is False:
            self.lock["uncertain"] = True
            raise StateError("Process termination was not confirmed. Check the process tree before recovery.")
        self.lock.pop("child", None)
        return result


@contextmanager
def execution(store: Store, pid: str, operation: str):
    """Serialize across threads and UI/CLI processes without holding SQLite open during Gradle."""
    active = Execution(store, pid, operation)
    with store.tx() as con:
        if (con.execute("SELECT 1 FROM project_settings WHERE project_id=? AND key='execution_lock'", (pid,)).fetchone()
                or con.execute("SELECT 1 FROM tasks WHERE project_id=? AND state IN ('LEASED','RUNNING','VERIFYING')", (pid,)).fetchone()):
            raise StateError("A project task is already running or awaiting recovery.")
        active._save(con)
    try:
        yield active
    except Exception as exc:
        store.add_event(pid, "controller", "EXECUTION_BLOCKED", {"operation": operation, "error": str(exc)[:400]})
        raise
    finally:
        with store.tx() as con:
            if operation == "remove":
                from .conversation import ConversationTransaction
                from .removal_apply import recover
                local = ConversationTransaction(store, con)
                current = local.get_setting(pid, "execution_lock") or {}
                journal = current.pop("removal", None)
                if current != active.lock:
                    raise StateError("Removal lock changed. Review the project before continuing.")
                # A successful commit clears the journal atomically with the card.
                # After any other exit restore only our writes, or keep the journal.
                if journal:
                    try:
                        recover(local, pid, journal)
                    except Exception:
                        active.lock.update(uncertain=True, removal=journal)
                    else:
                        store.event(con, pid, "controller", "REMOVAL_ROLLED_BACK", {})
            if active.lock.get("child") or active.lock.get("uncertain"):
                if "restore" in active.lock:
                    active.lock = active.restore_journal(con, allow_resolved=True)
                active.lock["uncertain"] = True
                active._save(con)
                store.event(con, pid, "controller", "RECOVERY_REQUIRED",
                            {k: v for k, v in active.lock.items() if k not in ("restore", "removal")})
            else:
                con.execute("DELETE FROM project_settings WHERE project_id=? AND key='execution_lock'", (pid,))
