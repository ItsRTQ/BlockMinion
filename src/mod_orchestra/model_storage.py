"""Private edit baselines and immutable, shareable designer history."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .execution import safe_path
from .state import StateError, Store


def replace_bytes(target: Path, data: bytes, *, receipt=False):
    """Keep the previous texture if a write or replace fails."""
    tmp = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    path = Path(tmp.name)
    try:
        with tmp:
            tmp.write(data)
        signature = _signature(path) if receipt else None
        path.replace(target)
        return signature
    finally:
        path.unlink(missing_ok=True)


def _hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _write_new(path, data, owned):
    """Record only files created by us, including partial writes after an I/O failure."""
    f = path.open("xb")
    try:
        with f:
            f.write(data)
    except BaseException:
        owned[path.name] = _hash(path)
        raise
    owned[path.name] = hashlib.sha256(data).hexdigest()


def _identity(path):
    st = path.lstat()
    return [st.st_dev, st.st_ino]


def _signature(path):
    st = path.lstat()
    return [st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size, _hash(path)]


_installation = ContextVar("designer_installation", default=None)


@contextmanager
def installation(root, connection, *, before_write=None):
    """Track only the writes of this direct install, never the worker's own edits."""
    written = {}
    conflicts = []

    def restore():
        for rel, (original, signature) in reversed(written.items()):
            try:
                path = safe_path(root, rel)
                if not path.is_file() or _signature(path) != signature:
                    conflicts.append(rel.name)
                elif original is None:
                    path.unlink()
                else:
                    replace_bytes(path, original)
            except (OSError, StateError):
                # Defer reporting until every independent rollback callback ran.
                conflicts.append(rel.name)

    connection.after_rollback.append(restore)
    token = _installation.set((root, written, before_write))
    try:
        yield conflicts
    finally:
        _installation.reset(token)


def _publish(target, data):
    root, written, before_write = _installation.get()
    rel = target.relative_to(root)
    current = safe_path(root, rel)
    if rel in written:
        original, signature = written[rel]
        if not current.is_file() or _signature(current) != signature:
            raise StateError("A design output changed during installation.")
    else:
        if before_write:
            before_write(current)
        original = current.read_bytes() if current.exists() else None
    written[rel] = original, replace_bytes(current, data, receipt=True)


def image_receipt(root, path, limit):
    """Snapshot a bounded sprite file, including an explicit receipt for missing outputs."""
    current = safe_path(root, path.relative_to(root))
    if not current.exists():
        return None
    if not current.is_file() or current.stat().st_size > limit:
        raise StateError(f"Cannot safely replace {current.name}.")
    return _signature(current)


def install_bytes(target, data):
    """Publish validated image bytes under the same rollback receipt as the manifest."""
    _publish(target, data)


def verify_installation():
    """Reject a concurrent edit without undoing it when restoring this delivery's other files."""
    root, written, _ = _installation.get()
    for rel, (_, expected) in written.items():
        current = safe_path(root, rel)
        if not current.is_file() or _signature(current) != expected:
            raise StateError("A design output changed during installation.")


def install_text(target, text):
    if _installation.get() is None:
        target.write_text(text, encoding="utf8")
    else:
        _publish(target, text.replace("\n", os.linesep).encode("utf8"))


def install_copy(source, target, *, move=False):
    if _installation.get() is not None:
        _publish(target, source.read_bytes())
    elif move:
        source.replace(target)
    else:
        shutil.copyfile(source, target)


def _retry_key(root, parent):
    return "snapshot-retry:" + Store.digest("asset", {"root": str(root), "parent": parent.as_posix()})


def _retire(root, folder, owned, *, store=None, retry=None):
    """No directory sweeps. Leave unrecognized files, modified baselines and links alone."""
    try:
        directory = safe_path(root, folder)
        if not directory.is_dir():
            return
        identity = _identity(directory)
        paths = [safe_path(root, p.relative_to(root)) for p in directory.iterdir()]
        if {p.name for p in paths} != set(owned) or any(not p.is_file() for p in paths):
            return
        remaining = {p.name: _signature(p) for p in paths}
        if retry is not None:
            if identity != retry["directory"] or remaining != retry["files"]:
                return
        elif any(signature[-1] != owned[name] for name, signature in remaining.items()):
            return
        try:
            for p in paths:
                if (_identity(directory) != identity
                        or _signature(safe_path(root, p.relative_to(root))) != remaining[p.name]):
                    return
                p.unlink()
                del remaining[p.name]
            if _identity(safe_path(root, folder)) == identity:
                directory.rmdir()
        except PermissionError:
            # Only closed edits get a second chance. A retry cannot issue another receipt.
            if store is not None:
                db = Store(store.path) if getattr(store, "connection", None) is not None else store
                db.set_global(_retry_key(root, folder.parent),
                              {"key": folder.name, "directory": identity, "files": remaining})
    except (OSError, StateError, sqlite3.Error):
        # A locked or ambiguous file must not turn a successful commit into a failed task.
        return


def _retry_closed_edit(store, root, parent, expected):
    """Consume at most one local receipt on the next edit of this same asset."""
    key = _retry_key(root, parent)
    with store.tx() as con:
        row = con.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()
        if not row:
            return
        con.execute("DELETE FROM settings WHERE key=?", (key,))
        try:
            receipt = json.loads(row[0])
            folder = receipt["key"]
            files = receipt["files"]
            if (not re.fullmatch("[0-9a-f]{24}", folder) or not isinstance(files, dict)
                    or not files.keys() <= expected.keys() or not isinstance(receipt["directory"], list)):
                return
        except (KeyError, TypeError, ValueError, RecursionError):
            return
        con.after_commit.append(lambda: _retire(root, parent / folder, files, retry=receipt))


@contextmanager
def baseline(store, root, parent, files):
    """One private folder per request, even for two requests during the same second."""
    _retry_closed_edit(store, root, parent, files)
    folder = Path(parent) / secrets.token_hex(12)
    directory = safe_path(root, folder)
    directory.mkdir(parents=True, exist_ok=False)
    owned = {}
    try:
        for name, source in files.items():
            data = source if isinstance(source, bytes) else safe_path(root, source.relative_to(root)).read_bytes()
            _write_new(safe_path(directory, name), data, owned)
        if getattr(store, "connection", None) is not None:
            store.connection.after_rollback.append(lambda: _retire(root, folder, owned))
        yield folder, owned
    except BaseException:
        _retire(root, folder, owned)
        raise


def release(store, root, parent, key, request):
    """Only requests made by the managed snapshot writer may retire their own files."""
    owned = request.get("baseline")
    if not isinstance(owned, dict) or not isinstance(key, str) or not re.fullmatch("[0-9a-f]{24}", key):
        return
    if not re.fullmatch(r"\.mod-orchestra/(model-edits|animate/(item|mob|projectile|block))/[a-z][a-z0-9_]*",
                        parent.as_posix()):
        return
    names = {"before.geo.json", "before.animation.json", "before.png"}
    if parent.parts[1] == "model-edits":
        names.update(("before.bbmodel", "request.json"))
    if set(owned) != names:
        return
    folder = Path(parent) / key
    if getattr(store, "connection", None) is not None:
        store.connection.after_commit.append(lambda: _retire(root, folder, owned, store=store))
    else:
        _retire(root, folder, owned, store=store)


def archive(root, run, sources, store=None):
    """Return actual relative paths, reusing matching bytes only within immutable preview history.

    Live models and installed assets must be independently editable. Never link them or
    overwrite an earlier run. A rejected delivery can remove its own directory safely.
    """
    history = safe_path(root, ".mod-orchestra/previews")
    if not run or Path(run).name != run or run in (".", ".."):
        raise StateError("Invalid preview history key")
    target = safe_path(history, run)
    previous = list(history.iterdir()) if history.is_dir() else []
    created = {}
    if getattr(store, "connection", None) is not None and not target.exists():
        store.connection.after_rollback.append(lambda: _retire(root, target.relative_to(root), created))
    paths = []
    for name, source in sources.items():
        if not name or Path(name).name != name or name in (".", ".."):
            raise StateError("Invalid preview filename")
        src = safe_path(root, source.relative_to(root))
        digest = _hash(src)
        for old in previous:
            candidate = safe_path(history, old.name)
            if not candidate.is_dir():
                continue
            path = safe_path(candidate, name)
            if path.is_file() and path.stat().st_size == src.stat().st_size and _hash(path) == digest:
                break
        else:
            target.mkdir(parents=True, exist_ok=True)
            path = safe_path(target, name)
            if path.exists():
                if _hash(path) != digest:
                    raise StateError("That preview version already exists.")
            else:
                _write_new(path, src.read_bytes(), created)
        paths.append(path.relative_to(root).as_posix())
    return paths


def preview_paths(root, archived):
    """Resolve only existing preview PNGs from the controller's historical references."""
    paths = []
    for value in archived:
        path = Path(value)
        if len(path.parts) != 4 or path.parts[:2] != (".mod-orchestra", "previews") or path.suffix != ".png":
            continue
        try:
            if safe_path(root, path).is_file():
                paths.append(path.as_posix())
        except (OSError, StateError):
            continue
    return sorted(paths, key=lambda p: Path(p).name)
