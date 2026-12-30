"""Retention for controller-owned launch scratch and temporary release protection."""
from __future__ import annotations

import errno
import json
import re
import secrets
import shutil
from contextlib import contextmanager
from pathlib import Path

from .evidence import sha256_file
from .execution import safe_path
from .state import StateError, Store


_KEY = "runtime_scratch"
_MAX_RETRIES = 2
_OUTPUTS = {
    "downloadAssets": {"prepare.gradle", "controller.log"},
    "runClient": {"launch.gradle", "controller.log", "options.txt"},
    "runServer": {"launch.gradle", "controller.log", "server.properties", "eula.txt"},
    "runGametest": {"launch.gradle", "controller.log", "server.properties", "eula.txt"},
}


def _receipts(store: Store, pid: str, root: Path) -> dict:
    # Backup restoration and draft switches cannot transfer ownership of runtime files.
    key = Store.digest("workspace", [str(root), store.project(pid)["created_at"]])
    data = store.get_setting(pid, _KEY)
    return data if isinstance(data, dict) and data.get("workspace") == key else {"workspace": key}


def _save(store: Store, pid: str, data: dict) -> None:
    # Only called under the execution lock. Keep a bounded working set, not an event per file.
    with store.tx() as con:
        con.execute("INSERT OR REPLACE INTO project_settings(project_id,key,value_json) VALUES(?,?,?)",
                    (pid, _KEY, json.dumps(data)))


def _identity(path: Path) -> list[int]:
    st = path.lstat()
    return [st.st_dev, st.st_ino]


def _fingerprint(path: Path) -> list:
    st = path.lstat()
    return [_identity(path), st.st_size, st.st_mtime_ns, sha256_file(path)]


def _scratch(root: Path, folder: Path, task: str) -> dict | None:
    """A single unknown entry, even an empty saves directory, protects the entire run."""
    safe_path(root, folder.relative_to(root))
    if not folder.is_dir():
        return None
    files = {}
    for child in folder.iterdir():
        safe_path(root, child.relative_to(root))
        if child.name == "resources" and child.is_dir() and not any(child.iterdir()):
            files[child.name] = _identity(child)
        elif child.name in _OUTPUTS[task] and child.is_file():
            files[child.name] = _fingerprint(child)
        else:
            return None
    return {"dir": _identity(folder), "files": files}


def _retire(root: Path, task: str, name: str, receipt: dict) -> None:
    if not re.fullmatch(f"blockminion-{task}-[1-9][0-9]{{0,4}}", name):
        return
    folder = root / "run" / name
    now = _scratch(root, folder, task)
    if not now or now["dir"] != receipt["dir"]:
        return
    # Earlier attempts can have removed only part of a locked folder.
    if any(receipt["files"].get(k) != v for k, v in now["files"].items()):
        return
    for filename in now["files"]:
        path = safe_path(root, folder.relative_to(root) / filename)
        if _identity(folder) != receipt["dir"]:
            return
        if filename == "resources":
            if _identity(path) != receipt["files"][filename]:
                return
            path.rmdir()
        else:
            if _fingerprint(path) != receipt["files"][filename]:
                return
            path.unlink()
    if _identity(folder) == receipt["dir"]:
        folder.rmdir()


def run_seed(root: Path, target: Path, task: str) -> dict | None:
    """Remember only files the controller itself just wrote, before launching."""
    try:
        return _scratch(root, target, task)
    except (OSError, StateError):
        return None


@contextmanager
def track_run(active, root: Path, task: str, target: Path):
    """Remember a failed startup too. Leave any potentially live process alone."""
    seed = run_seed(root, target, task)
    try:
        yield
    finally:
        if not active.lock.get("child") and not active.lock.get("uncertain"):
            finish_run(active.store, active.pid, root, task, target, seed)


def finish_run(store: Store, pid: str, root: Path, task: str, target: Path, seed: dict | None) -> None:
    """Keep the latest diagnostic. Retry locks only on the next two approved runs."""
    data = _receipts(store, pid, root)
    pending = {}
    for name, receipt in data.get(task, {}).items():
        if name == target.name:
            continue
        try:
            _retire(root, task, name, receipt)
        except OSError as exc:
            retries = receipt.get("retries", 0)
            if retries < _MAX_RETRIES and (isinstance(exc, PermissionError) or exc.errno == errno.EBUSY
                                           or getattr(exc, "winerror", None) in (32, 33)):
                pending[name] = receipt | {"retries": retries + 1}
        except StateError:
            pass  # An alias or another unsafe path forfeits automatic cleanup.
    current = run_seed(root, target, task)
    if seed and current and current["dir"] == seed["dir"] and all(
            k in ("resources", "controller.log") or v == seed["files"].get(k)
            for k, v in current["files"].items()):
        pending[target.name] = current
    data[task] = pending
    _save(store, pid, data)


def _copy_new(source: Path, target: Path) -> list[int]:
    identity = None
    try:
        with source.open("rb") as original, target.open("xb") as copy:
            identity = _identity(target)
            shutil.copyfileobj(original, copy)
        return identity
    except Exception:
        if identity and _identity(safe_path(target.parent, target.name)) == identity:
            target.unlink()
        raise


def _saved_path(root: Path, receipt: dict) -> Path | None:
    if not re.fullmatch(r"blockminion-[0-9a-f]{16}\.recovery", receipt["name"]):
        return None
    saved = safe_path(root, Path("build") / receipt["name"])
    if saved.is_file() and _fingerprint(saved) == receipt["fingerprint"]:
        return saved
    return None


def protect_release(store: Store, pid: str, root: Path, jar: Path, previous: dict | None) -> None:
    """Hold one proven release outside Gradle's output directories during a rebuild."""
    if not previous or previous["actor"] != "controller" or not previous.get("artifact_sha256"):
        return
    data = _receipts(store, pid, root)
    if not jar.is_file() or sha256_file(jar) != previous["artifact_sha256"]:
        return
    if saved_info := data.get("release"):
        # A failed build can already have left the last good bytes in safekeeping.
        if path := _saved_path(root, saved_info):
            if saved_info["fingerprint"][-1] == previous["artifact_sha256"]:
                return
            # Previous cleanup was interrupted. Do not lose ownership of a
            # locked recovery file by overwriting its receipt.
            path.unlink()
    name = f"blockminion-{secrets.token_hex(8)}.recovery"
    saved = safe_path(root, Path("build") / name)
    identity = _copy_new(jar, saved)
    try:
        fingerprint = _fingerprint(saved)
        if fingerprint[-1] != previous["artifact_sha256"] or fingerprint[0] != identity:
            raise StateError("The previous release changed while preparing the rebuild.")
        data["release"] = {"name": name, "original": jar.name, "fingerprint": fingerprint}
        _save(store, pid, data)
    except Exception:
        if _identity(safe_path(root, saved.relative_to(root))) == identity:
            saved.unlink()
        raise


def finish_build(store: Store, pid: str, root: Path, jar: Path, passed: bool) -> None:
    """Never restore evidence or overwrite an unexpected replacement at the release path."""
    data = _receipts(store, pid, root)
    receipt = data.get("release")
    if not receipt:
        return
    try:
        if saved := _saved_path(root, receipt):
            if not passed:
                safe_path(root, jar.relative_to(root))
                if receipt["original"] != jar.name:
                    return
                if not jar.exists():
                    _copy_new(saved, jar)
                if not jar.is_file() or sha256_file(jar) != receipt["fingerprint"][-1]:
                    # Another file now occupies the output. Keep the verified bytes
                    # separately until a subsequent approved rebuild succeeds.
                    store.add_event(pid, "controller", "RELEASE_RETAINED", {"file": saved.name})
                    return
            saved.unlink()
        del data["release"]
        _save(store, pid, data)
    except (OSError, StateError):
        # A locked recovery file can be retired after the next approved build.
        return
