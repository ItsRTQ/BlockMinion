"""Private edit baselines and immutable, shareable designer history."""
from __future__ import annotations

import hashlib
import re
import secrets
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .execution import safe_path
from .state import StateError


def replace_bytes(target: Path, data: bytes) -> None:
    """Keep the previous texture if a write or replace fails."""
    tmp = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    path = Path(tmp.name)
    try:
        with tmp:
            tmp.write(data)
        path.replace(target)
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


def _retire(root, folder, owned):
    """No directory sweeps. Leave unrecognized files, modified baselines and links alone."""
    try:
        directory = safe_path(root, folder)
        if not directory.is_dir():
            return
        paths = [safe_path(root, p.relative_to(root)) for p in directory.iterdir()]
        if {p.name for p in paths} != set(owned) or any(not p.is_file() or _hash(p) != owned[p.name] for p in paths):
            return
        for p in paths:
            safe_path(root, p.relative_to(root)).unlink()
        directory.rmdir()
    except (OSError, StateError):
        # A locked or ambiguous file must not turn a successful commit into a failed task.
        return


@contextmanager
def baseline(store, root, parent, files):
    """One private folder per request, even for two requests during the same second."""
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
        store.connection.after_commit.append(lambda: _retire(root, folder, owned))
    else:
        _retire(root, folder, owned)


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
